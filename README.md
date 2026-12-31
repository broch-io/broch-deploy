# broch-deploy

Deployment examples for running [Broch](https://broch.io) on your own infrastructure.

If you're looking for **the application** itself, the public docs at <https://broch.io/docs> are the entry point. This repo is for the people running it themselves — VM templates and compose files, all version-aware.

## What's in here

```text
broch-deploy/
├── docker-compose/
│   ├── with-postgres/                # broch + Postgres + Caddy auto-TLS. Public-internet use.
│   ├── with-postgres-external/       # broch + Caddy + external managed Postgres.
│   ├── with-postgres-byo-cert/       # broch + Postgres + Caddy serving a cert YOU provide.
│   ├── installer/                    # One command that sets up with-postgres on an Ubuntu or Debian host.
│   ├── caddy-tls/                    # Canonical per-provider Caddy DNS-01 fragments (shared by every target).
│   └── broch-compose.service         # Optional systemd boot unit for a Compose host.
├── bicep/
│   └── azure-vm/                     # Azure VM template — single VM + Key Vault + optional managed Postgres.
├── cloudformation/
│   └── aws-vm/                       # AWS VM template — single EC2 + Route 53 DNS-01 via instance role + optional RDS.
├── setup-broch/                      # GitHub Action: the Broch CLI in a GitHub Actions job, signed in as a workload.
└── CHANGELOG.md                      # What changed in each Broch server release.
```

Pick the directory that matches where you want to run Broch. Each has its own README with the commands to deploy it and the values you'll need to fill in.

## The Broch server image

```text
ghcr.io/broch-io/broch:<version>
```

The image is a public GHCR package — pull it directly, no authentication needed:

```sh
docker pull ghcr.io/broch-io/broch:2.2.0
```

Each release is tagged with its full version (`X.Y.Z`); `latest` points at the newest release. For production we recommend pinning to a specific version, as above, rather than `:latest` — every example here ships pinned.

From 2.1.2 on, every release's image stays published, so you can pin a version and roll back to it (after restoring your pre-upgrade backup, if the newer release migrated the database). The newest minor is supported: fixes, security fixes included, ship as patch releases on it, so upgrade to get them. The [changelog](CHANGELOG.md) records what changed in each release and lists anything that needs action when you upgrade. The [versioning policy](https://broch.io/docs/self-hosting/versioning/) explains what each kind of release may change and how to roll back.

## Picking an example

| Goal                                                          | Use                                                                          |
| ------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| Single-VM Broch on the public internet (Caddy auto-TLS)       | [`docker-compose/with-postgres/`](docker-compose/with-postgres/)             |
| The same, set up for you by one command on Ubuntu or Debian    | [`docker-compose/installer/`](docker-compose/installer/)                     |
| Same as above but Broch points at a managed/external Postgres | [`docker-compose/with-postgres-external/`](docker-compose/with-postgres-external/) |
| Same as above but with a wildcard cert YOU provide (the route for any certificate of your own) | [`docker-compose/with-postgres-byo-cert/`](docker-compose/with-postgres-byo-cert/) |
| **A VM on Azure** (one deploy: VM + Key Vault + wildcard TLS; optional managed Postgres) | [`bicep/azure-vm/`](bicep/azure-vm/)         |
| **A VM on AWS** (one stack: EC2 + Route 53 DNS-01 via the instance role; optional RDS)   | [`cloudformation/aws-vm/`](cloudformation/aws-vm/) |

The two **VM templates** (`bicep/azure-vm`, `cloudformation/aws-vm`) are the most turnkey shapes: a single deployment that runs the canonical docker-compose stack verbatim on one VM, with wildcard TLS issued automatically via ACME DNS-01. They use managed certificates only: Caddy issues the Share certificate and the Access certificate through one DNS credential (the providers each template supports are below). The AWS template keeps every secret in Secrets Manager, out of user data. The Azure template keeps the master key, the setup token and the database and DNS credentials in Key Vault; a registry token you supply is not kept there and travels in the VM's boot configuration (`customData`), which a subscription Reader can decode.

Every example uses the same dependency footprint — broch needs Postgres (the only supported database), an identity provider (sign-in is set up in the app after the deploy, unlocked with a one-time setup token), and a wildcard hostname. Every example is public-facing and terminates TLS. A Broch license is activated in-app after first sign-in, not supplied at boot. All of them run Broch on a single VM and differ in the **TLS source**: Caddy ACME (auto) or a BYO cert (manual rotation, Compose `with-postgres-byo-cert` only).

The Azure VM template issues through Cloudflare, Azure DNS or Route 53; the AWS VM template through Cloudflare or Route 53. If your DNS is hosted elsewhere, host the zone that holds your Broch names with a provider your template supports. Access is part of every VM install, and one DNS credential issues both certificates, so that zone must hold both the Share host (say `broch.example.com`) and the Access domain (`access.example.com`): a zone delegated for the Share subdomain alone does not work. When the provider's zone is an ancestor of your domain, name it: `dnsZoneName` (Azure), `DnsZoneName` (AWS with Cloudflare) or that zone's `HostedZoneId` (AWS with Route 53). Each VM README's zone section has the details.

For other platforms (DigitalOcean, GCP, Hetzner, on-prem) the docker-compose examples translate cleanly — `with-postgres` is a complete production-shape stack that you can `scp` to any Linux VM.

To use Broch from a GitHub Actions job (the job reaches Access and Share as a workload, signed in with its own GitHub OIDC token), see [`setup-broch/`](setup-broch/).

## Version compatibility

Examples in `main` track the **current stable** Broch server release, which is the supported one: fixes ship as patch releases on it, so keeping up is the supported path. From 2.1.2 on, older release images stay published, so a pinned deployment can roll back, but they get no fixes. We don't duplicate examples per version: the templates take the Broch version as a setting and deploy every release since 2.1.2, the first published 2.x release (it starts afresh: there is no in-place upgrade from 1.x). Most things stay the same release-to-release, and when something deployment-affecting does change (a new setting worth knowing, a new resource), it's called out in the [changelog](CHANGELOG.md)'s **Deploy impact** section. From 2.1.0, the templates follow the same [versioning policy](https://broch.io/docs/self-hosting/versioning/) as the server: a template change only adds parameters, each with a default, and removing or renaming one waits for a major.

## Contributing

Found a bug in an example, or want to contribute a new platform? PRs welcome. Examples should be:

- **Minimal** — only the env vars and resources Broch needs, nothing extra.
- **Version-pinned** — every example pins the Broch image to a concrete version, not `:latest`.
- **Documented** — each example dir has a README explaining what it deploys and what the user has to fill in.

## License

MIT — see [LICENSE](LICENSE).
