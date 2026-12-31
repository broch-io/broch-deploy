#!/usr/bin/env python3
"""Guard: the Caddy DNS-01 provider config has ONE source, and every target loads the RIGHT fragment.

`docker-compose/caddy-tls/<provider>.caddy` is the single source of truth for each provider's Caddy
`tls { dns <provider> ... }` block + DNS-01 propagation tuning. Every deploy target consumes those
fragments rather than re-typing the block:

  - docker-compose/*/tls.caddy               -> active block IS cloudflare.caddy
  - bicep/azure-vm/main.bicep                -> loadTextContent(... caddy-tls/<f>.caddy), ternary-select
  - cloudformation/aws-vm/build.sh+template  -> base64-embeds the fragments, selects one at boot

Each target selects its provider at a different layer (a bicep ternary, a boot-time shell case in
the CFN template), and most provider paths are not exercised by a live deploy
on every change -- so this guard checks CORRESPONDENCE, not just presence: every target must select
the fragment whose (plugin, credential env keys) match the provider it is wiring, including the two
Route 53 variants. Pure static, no cloud. Exit 0 = in sync, 1 = drift.

Later sections guard the rest of the Caddy wiring the same way: the auto-DNS fragment (5), the
Access writer and certificate bridge (6), the network namespace caddy and broch share
with the netns service (7), the hostname Broch provides under on-broch.io (8), and what the Compose
installer asks for and writes (9).

CANONICAL CATALOG -- the single source of truth this guard validates every target against. A new
fragment / provider must be added here (and to each target) together, or the guard fails.
"""
import importlib.util
import os
import re
import sys

REPO = os.environ.get("REPO_ROOT") or os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TLS_DIR = f"{REPO}/docker-compose/caddy-tls"
WP = f"{REPO}/docker-compose/with-postgres/docker-compose.yml"
WPE = f"{REPO}/docker-compose/with-postgres-external/docker-compose.yml"
WP_TLS = f"{REPO}/docker-compose/with-postgres/tls.caddy"
WPE_TLS = f"{REPO}/docker-compose/with-postgres-external/tls.caddy"
BICEP = f"{REPO}/bicep/azure-vm/main.bicep"
BUILD = f"{REPO}/cloudformation/aws-vm/build.sh"
CFN = f"{REPO}/cloudformation/aws-vm/template.yaml"

RESOLVERS = "resolvers 1.1.1.1 8.8.8.8"
PROP_TIMEOUT = "propagation_timeout 300s"
# Caddy dns plugin -> required propagation_delay FLOOR (slow providers only).
SLOW_DELAY = {"route53": "propagation_delay 60s"}

# fragment file -> (Caddy dns plugin, frozenset of {env.*} credential keys the block must reference).
# The supported providers are Cloudflare, Azure DNS and Route 53; nothing else may come back.
CATALOG = {
    "cloudflare.caddy":     ("cloudflare",     frozenset({"CLOUDFLARE_API_TOKEN"})),
    "route53.caddy":        ("route53",        frozenset({"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"})),
    "route53-iam.caddy":    ("route53",        frozenset()),  # bare 'dns route53' -- instance role
    "azure-mi.caddy":       ("azure",          frozenset({"AZURE_DNS_SUBSCRIPTION_ID", "AZURE_DNS_RESOURCE_GROUP"})),
    "azure-spn.caddy":      ("azure",          frozenset({"AZURE_DNS_SUBSCRIPTION_ID", "AZURE_DNS_RESOURCE_GROUP",
                                                          "AZURE_DNS_TENANT_ID", "AZURE_DNS_CLIENT_ID", "AZURE_DNS_CLIENT_SECRET"})),
}
# Credential keys of the removed providers (Google Cloud DNS, DigitalOcean DNS, GoDaddy): no compose
# file may pass them to Caddy again.
REMOVED_KEYS = frozenset({"GCP_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS", "DO_AUTH_TOKEN", "GODADDY_API_TOKEN"})

# Which fragment each target's provider selector MUST resolve to (pins the route53 / azure variants).
BICEP_EXPECT = {  # dnsProvider param value -> fragment file (explicit-keys route53: Azure VM has no instance role)
    "Cloudflare": "cloudflare.caddy", "AzureDns": "azure-mi.caddy",
    "AzureDnsServicePrincipal": "azure-spn.caddy", "Route53": "route53.caddy",
}
CFN_EXPECT = {  # DnsProvider value -> (build.sh var suffix, __PLACEHOLDER__, fragment file). route53 = instance role.
    "Cloudflare":     ("cloudflare",     "__TLS_CLOUDFLARE_B64__",     "cloudflare.caddy"),
    "Route53":        ("route53",        "__TLS_ROUTE53_B64__",        "route53-iam.caddy"),
}

errors, notes = [], []


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def env_refs(block):
    return frozenset(re.findall(r"\{env\.([A-Z0-9_]+)\}", block))


# --- 1. POLICY + CATALOG: the fragment dir is exactly the catalog, each fragment conforms ---------
present = {f for f in os.listdir(TLS_DIR) if f.endswith(".caddy")}
for extra in sorted(present - set(CATALOG)):
    errors.append(f"caddy-tls/{extra}: fragment not in the guard CATALOG (add it, with its plugin+env keys)")
for miss in sorted(set(CATALOG) - present):
    errors.append(f"caddy-tls/{miss}: CATALOG fragment missing from the directory")

for fname, (plugin, keys) in CATALOG.items():
    if fname not in present:
        continue
    block = read(f"{TLS_DIR}/{fname}")
    label = f"caddy-tls/{fname}"
    got = re.search(r"\bdns\s+([A-Za-z0-9]+)", block)
    if not got or got.group(1) != plugin:
        errors.append(f"{label}: expected 'dns {plugin}', found {got.group(1) if got else 'no dns directive'}")
    if env_refs(block) != keys:
        errors.append(f"{label}: env refs {sorted(env_refs(block))} != expected {sorted(keys)}")
    if RESOLVERS not in block:
        errors.append(f"{label}: missing '{RESOLVERS}'")
    if PROP_TIMEOUT not in block:
        errors.append(f"{label}: missing '{PROP_TIMEOUT}'")
    if plugin in SLOW_DELAY:
        if SLOW_DELAY[plugin] not in block:
            errors.append(f"{label}: slow provider '{plugin}' needs '{SLOW_DELAY[plugin]}'")
    elif "propagation_delay" in block:
        errors.append(f"{label}: fast provider '{plugin}' must NOT set propagation_delay")
if not errors:
    notes.append(f"{len(CATALOG)} fragments conform to the catalog (plugin + env keys + tuning)")


# --- 2. bicep: each dnsProvider selects the RIGHT fragment (variant-pinned), none inlined ---------
bicep_txt = read(BICEP)
if re.search(r"var\s+tls[A-Za-z0-9]*\s*=\s*'tls\s*\{", bicep_txt):
    errors.append("bicep/azure-vm: re-inlines a tls{...} literal -- must loadTextContent the fragment")
b_var2file = dict(re.findall(r"var\s+(tls[A-Za-z0-9]+)\s*=\s*loadTextContent\('\.\./\.\./docker-compose/caddy-tls/([\w.-]+)'\)", bicep_txt))
# the autoTlsCaddy ternary: dnsProvider == 'X' ? tlsY  (+ a trailing else var for the last provider)
auto = re.search(r"var\s+autoTlsCaddy\s*=\s*(.+)", bicep_txt)
b_prov2var = dict(re.findall(r"dnsProvider\s*==\s*'(\w+)'\s*\?\s*(tls[A-Za-z0-9]+)", auto.group(1) if auto else ""))
else_var = re.search(r":\s*(tls[A-Za-z0-9]+)\)+\s*$", auto.group(1)) if auto else None
if else_var:  # the final else is the provider NOT matched by a `dnsProvider ==` test
    matched = set(b_prov2var)
    unmatched = [p for p in BICEP_EXPECT if p not in matched]
    if len(unmatched) == 1:
        b_prov2var[unmatched[0]] = else_var.group(1)
for prov, want_file in BICEP_EXPECT.items():
    var = b_prov2var.get(prov)
    got_file = b_var2file.get(var) if var else None
    if got_file != want_file:
        errors.append(f"bicep/azure-vm: dnsProvider '{prov}' selects {got_file or var or '???'}, expected {want_file}")
if not any("bicep" in e for e in errors):
    notes.append(f"bicep selects the correct fragment for all {len(BICEP_EXPECT)} providers (route53 = explicit keys)")


# --- 3. CFN: build.sh embeds the right fragments; template selects them; placeholder sets match ---
build_txt, cfn_txt = read(BUILD), read(CFN)
c_var2file = dict(re.findall(r'tls_(\w+)_b64="\$\(base64 "\$tls/([\w.-]+)"', build_txt))
# placeholders build.sh actually substitutes (python loop) vs placeholders present in the template
build_ph = set(re.findall(r'\("(__TLS_\w+__)",\s*"\w+"\)', build_txt))
tmpl_ph = set(re.findall(r"__TLS_\w+_B64__", cfn_txt))
if build_ph != tmpl_ph:
    errors.append(f"cloudformation/aws-vm: build.sh placeholders {sorted(build_ph)} != template "
                  f"placeholders {sorted(tmpl_ph)} -- a template __TLS_*__ would ship unsubstituted")
# each DnsProvider case must be the base64-decode shape selecting the RIGHT placeholder+fragment
c_case = dict(re.findall(r"(\w+)\)\s*printf\s+'%s'\s+'(__TLS_\w+_B64__)'\s*\|\s*base64\s+-d", cfn_txt))
c_default = re.search(r"\*\)\s*printf\s+'%s'\s+'(__TLS_\w+_B64__)'\s*\|\s*base64\s+-d", cfn_txt)
if c_default:
    c_case["Route53"] = c_default.group(1)  # DnsProvider AllowedValues make the *) branch == Route53
for prov, (var, ph, frag) in CFN_EXPECT.items():
    if c_case.get(prov) != ph:
        errors.append(f"cloudformation/aws-vm: DnsProvider '{prov}' case selects {c_case.get(prov)}, expected {ph}")
    if c_var2file.get(var) != frag:
        errors.append(f"cloudformation/aws-vm: build.sh embeds '{c_var2file.get(var)}' for {var}, expected {frag}")
if re.search(r"printf\s+['\"]tls\s*\{", cfn_txt):
    errors.append("cloudformation/aws-vm: re-inlines a printf 'tls{...}' -- must embed+decode the fragment")
# ALL __*_B64__ placeholders (not just the TLS set above) must match build.sh's substitution
# tuple exactly -- a template placeholder build.sh does not substitute ships as literal garbage.
all_build_ph = set(re.findall(r'\("(__\w+__)",\s*"\w+"\)', build_txt))
all_tmpl_ph = set(re.findall(r"__[A-Z][A-Z0-9_]*_B64__", cfn_txt))
if all_build_ph != all_tmpl_ph:
    errors.append(f"cloudformation/aws-vm: build.sh substitution set {sorted(all_build_ph)} != template "
                  f"placeholder set {sorted(all_tmpl_ph)}")
if not any("cloudformation" in e for e in errors):
    notes.append("CFN embeds+selects the correct fragment per provider (route53 = instance-role variant)")


# --- 4. compose: tls.caddy active block IS cloudflare.caddy; env parity + coverage ---------------
canonical_cf = read(f"{TLS_DIR}/cloudflare.caddy").strip()
for path in (WP_TLS, WPE_TLS):
    active = "\n".join(l for l in read(path).splitlines() if not l.lstrip().startswith("#")).strip()
    if active != canonical_cf:
        errors.append(f"{os.path.relpath(path, REPO)}: active tls block is not identical to caddy-tls/cloudflare.caddy")


def mapping(value, label):
    """value when it is a YAML mapping; otherwise record a finding and return {} (never crash)."""
    if isinstance(value, dict):
        return value
    errors.append(f"{label}: expected a YAML mapping, found {type(value).__name__}")
    return {}


def sequence(value, label):
    """value when it is a YAML list ([] when absent); otherwise record a finding and return [] (never crash)."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    errors.append(f"{label}: expected a YAML list, found {type(value).__name__}")
    return []


def env_entries(env):
    """A Compose environment as (name, value-or-None) pairs: a mapping or a list of NAME=value. Anything
    else reads as empty, so the keys the caller requires are then reported missing."""
    if isinstance(env, dict):
        return [(str(k), v) for k, v in env.items()]
    if not isinstance(env, list):
        return []
    pairs = []
    for item in env:
        name, sep, value = str(item).partition("=")
        pairs.append((name.strip(), value if sep else None))
    return pairs


def load_yaml(text, label):
    import yaml
    try:
        return mapping(yaml.safe_load(text), label)
    except yaml.YAMLError as err:
        errors.append(f"{label}: does not parse as YAML ({err})")
        return {}


def caddy_env_keys(path):
    doc = load_yaml(read(path), os.path.relpath(path, REPO))
    services = mapping(doc.get("services") or {}, f"{os.path.relpath(path, REPO)} services")
    env = mapping(services.get("caddy") or {}, f"{os.path.relpath(path, REPO)} caddy").get("environment", {})
    return {name.split(":", 1)[0].strip() for name, _ in env_entries(env)}


all_keys = {k for _, ks in CATALOG.values() for k in ks}
wp_all, wpe_all = caddy_env_keys(WP), caddy_env_keys(WPE)
wp_keys, wpe_keys = wp_all & all_keys, wpe_all & all_keys
for label, keys in (("with-postgres", wp_all), ("with-postgres-external", wpe_all)):
    if keys & REMOVED_KEYS:
        errors.append(f"{label}/docker-compose.yml: caddy passes credentials of a removed DNS provider: "
                      f"{sorted(keys & REMOVED_KEYS)}")
if wp_keys != wpe_keys:
    errors.append("compose Caddy DNS-01 env block DIVERGES between the two compose files: "
                  f"only-wp={sorted(wp_keys - wpe_keys)} only-wpe={sorted(wpe_keys - wp_keys)}")
else:
    notes.append(f"compose env provider keys match across both files ({len(wp_keys)} keys)")
# every env key the compose/bicep/CFN fragments need must be in the compose block.
need = {k for _, ks in CATALOG.values() for k in ks}
missing = sorted(need - wpe_keys)
if missing:
    errors.append(f"compose caddy env block is missing fragment env keys: {missing}")


# --- 5. auto-DNS (dynamic-dns.caddy): the caddy-dynamicdns wiring moves together everywhere -------
# DnsAutoRecords=Auto renders a `dynamic_dns { … }` block into /opt/broch/dynamic-dns.caddy, imported
# by the Caddyfile's GLOBAL options block. caddy fetches the IP to advertise from broch
# (ip_source simple_http http://localhost:8080/internal/public-ip); the appliances seed broch with the
# platform IP via BROCH_PUBLIC_IP -> API__PUBLICIP. Five things must stay in lockstep or auto-DNS
# silently no-ops or boot-fails on the un-updated path (the appliance embeds ONE compose per mode):
DDNS_DIRS = ["with-postgres", "with-postgres-external"]
DDNS_IMPORT = "import /etc/caddy/dynamic-dns.caddy"
DDNS_MOUNT = "./dynamic-dns.caddy:/etc/caddy/dynamic-dns.caddy"
DDNS_MODULE = "caddy-dynamicdns"


def dockerfile_code(directory: str) -> str:
    """A stack's Caddy.Dockerfile without its comment lines, which name the modules too."""
    lines = read(f"{REPO}/docker-compose/{directory}/Caddy.Dockerfile").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


# The exact mapping the broch service must carry -- the key ALONE is not enough: it must be fed from
# the deploy's BROCH_PUBLIC_IP seed (`API__PUBLICIP: ${BROCH_PUBLIC_IP...}`), or a wrong/renamed value
# passes a key-presence check while the seed silently never reaches broch.
BROCH_IP_MAP = "API__PUBLICIP: ${BROCH_PUBLIC_IP"


ddns_before = len(errors)
# (a) the default fragment is byte-identical across the two compose dirs (docker-direct ships both;
#     the appliances GENERATE their own copy at deploy, like tls.caddy).
ddns_frag = [read(f"{REPO}/docker-compose/{d}/dynamic-dns.caddy") for d in DDNS_DIRS]
if ddns_frag[0] != ddns_frag[1]:
    errors.append("dynamic-dns.caddy DIVERGES between with-postgres and with-postgres-external "
                  "(keep the default fragment byte-identical)")
for d in DDNS_DIRS:
    caddyfile = read(f"{REPO}/docker-compose/{d}/Caddyfile")
    compose = read(f"{REPO}/docker-compose/{d}/docker-compose.yml")
    dockerfile = dockerfile_code(d)
    # (b) import AND mount move together -- an import with no mount boot-fails; a mount with no import
    #     is silently inert.
    if DDNS_IMPORT not in caddyfile:
        errors.append(f"{d}/Caddyfile: missing '{DDNS_IMPORT}' global-options import (auto-DNS never loads)")
    elif DDNS_MOUNT not in compose:
        errors.append(f"{d}/docker-compose.yml: imports the fragment but does NOT mount it "
                      "(caddy fails to boot on the missing import target)")
    # (c) the escape-hatch on-box Caddy.Dockerfile must compile in caddy-dynamicdns, else an
    #     escape-hatch build boot-fails on the `dynamic_dns` global option.
    if DDNS_MODULE not in dockerfile:
        errors.append(f"{d}/Caddy.Dockerfile: does not compile in {DDNS_MODULE} "
                      "(escape-hatch build boot-fails on the dynamic_dns option)")
    # (d) broch must receive the seeded IP via the exact BROCH_PUBLIC_IP -> API__PUBLICIP mapping, or
    #     caddy's ip_source (http://localhost:8080/internal/public-ip) gets no IP and no records are written.
    if BROCH_IP_MAP not in compose:
        errors.append(f"{d}/docker-compose.yml: broch service must map `{BROCH_IP_MAP}...}}` -- key "
                      "presence alone is not enough; a wrong value means the BROCH_PUBLIC_IP seed never "
                      "reaches broch and no auto-DNS records are written")
# (e) the byo-cert Caddyfile must NOT import it (no DNS credential -> records stay manual).
if DDNS_IMPORT in read(f"{REPO}/docker-compose/with-postgres-byo-cert/Caddyfile"):
    errors.append("with-postgres-byo-cert/Caddyfile: imports the auto-DNS fragment, but byo-cert has "
                  "no DNS credential -- remove it (records can never be managed there)")
if len(errors) == ddns_before:
    notes.append("auto-DNS fragment moves in lockstep (byte-identical, import+mount, dockerfile, seed key, byo-excluded)")


# --- 6. Access: the caddy access-site writer and the access-cert bridge move together ----
# Both scripts are copied into with-postgres-external (the VM appliances embed the two compose files
# whole). A fix to one copy that misses the other leaves that shape issuing, or copying, the Access
# certificate differently.
ACCESS_IMPORT = "import /etc/caddy/access.caddy"
ACCESS_VOLUME = "access_cert:/run/broch-access-cert:ro"
# The bridge reads Caddy's storage read-only and writes only the volume broch mounts; its script
# hard-codes these container paths, so the mounts move with it. The managed variants take only
# Caddy's certificate: a certificate of your own is with-postgres-byo-cert's job, so no ./certs
# mount, supplied-pair path or BROCH_ACCESS_AUTO_CERT switch may come back here.
BRIDGE_VOLUMES = {"caddy_data:/caddy-data:ro", "access_cert:/out"}
SUPPLIED_PAIR_MARKERS = ("BROCH_ACCESS_AUTO_CERT", "/etc/caddy/certs", "/byo", "certs/access")
CADDY_STORAGE = "caddy_data:/data"
# Broch reads the Access domain from the same .env value as Caddy and the bridge.
ACCESS_DOMAIN_ENV = ("API__ACCESSDOMAINNAME", "${BROCH_ACCESS_DOMAIN:-}")
access_before = len(errors)


def compose_services(text, label):
    services = mapping(load_yaml(text, label).get("services") or {}, f"{label} services")
    # A service that is not a mapping is reported and then read as absent.
    return {name: mapping(service or {}, f"{label} service {name}") for name, service in services.items()}


def env_names(service):
    return {name for name, _ in env_entries(service.get("environment"))}


def env_value(service, key):
    return next((value for name, value in env_entries(service.get("environment")) if name == key), None)


def group_ids(service, label, name):
    return {str(g) for g in sequence(service.get("group_add"), f"{label}: {name} group_add")}


def short_volumes(service, label, name):
    """The service's short-syntax volume strings; any other entry (long syntax) is a finding."""
    entries = sequence(service.get("volumes"), f"{label}: {name} volumes")
    for entry in entries:
        if not isinstance(entry, str):
            errors.append(f"{label}: {name} has a volume entry this guard cannot check ({entry!r}); "
                          "use the short `source:target[:ro]` form")
    return {entry for entry in entries if isinstance(entry, str)}


def script(service, field):
    value = service.get(field)
    return value[2] if isinstance(value, list) and len(value) == 3 and value[:2] == ["/bin/sh", "-c"] else None


shapes = {"with-postgres": (compose_services(read(WP), "with-postgres/docker-compose.yml"), "broch"),
          "with-postgres-external": (compose_services(read(WPE), "with-postgres-external/docker-compose.yml"), "broch")}
canonical = shapes["with-postgres"][0]
for label, (services, broch_name) in shapes.items():
    caddy, bridge, broch = (services.get(name, {}) or {} for name in ("caddy", "access-cert", broch_name))
    for service, field, what in ((caddy, "command", "caddy access-site writer"), (bridge, "entrypoint", "access-cert bridge")):
        mine, want = script(service, field), script(canonical.get("caddy" if service is caddy else "access-cert", {}), field)
        if mine is None:
            errors.append(f"{label}: the {what} is missing or not a /bin/sh -c script")
        elif mine != want:
            errors.append(f"{label}: the {what} differs from docker-compose/with-postgres's (keep every copy identical)")
    for name, service, keys in (("caddy", caddy, {"BROCH_ACCESS_DOMAIN", "BROCH_WILDCARD_HOSTNAME"}),
                                ("access-cert", bridge, {"BROCH_ACCESS_DOMAIN", "BROCH_WILDCARD_HOSTNAME"})):
        if keys - env_names(service):
            errors.append(f"{label}: {name} service lacks {sorted(keys - env_names(service))} in its environment")
    # The bridge compares the Access domain with the Share host Caddy serves, so it must read the
    # same .env values Caddy does: with BROCH_ACCESS_DOMAIN equal to the Share host its glob would
    # otherwise match Caddy's Share wildcard certificate and copy the Share key into access_cert.
    for key in ("BROCH_ACCESS_DOMAIN", "BROCH_WILDCARD_HOSTNAME"):
        if bridge and env_value(bridge, key) != env_value(caddy, key):
            errors.append(f"{label}: access-cert sets {key} to {env_value(bridge, key)!r}, but caddy sets it to "
                          f"{env_value(caddy, key)!r} (the bridge must compare the same values Caddy uses)")
    if bridge and bridge.get("init") is not True:
        errors.append(f"{label}: access-cert needs `init: true`, or each stop waits out the 10 s timeout")
    caddy_volumes, broch_volumes = short_volumes(caddy, label, "caddy"), short_volumes(broch, label, broch_name)
    bridge_volumes = short_volumes(bridge, label, "access-cert")
    if bridge and bridge_volumes != BRIDGE_VOLUMES:
        errors.append(f"{label}: access-cert volumes {sorted(bridge_volumes)} != {sorted(BRIDGE_VOLUMES)} "
                      "(Caddy's storage read-only, the access_cert volume read-write)")
    if CADDY_STORAGE not in caddy_volumes:
        errors.append(f"{label}: caddy must keep its storage in {CADDY_STORAGE}, the volume the bridge reads")
    if "10443" not in group_ids(broch, label, broch_name) or ACCESS_VOLUME not in broch_volumes:
        errors.append(f"{label}: {broch_name} must have group_add 10443 and mount {ACCESS_VOLUME} (the bridge's output)")
    for name, service, volumes in (("caddy", caddy, caddy_volumes), ("access-cert", bridge, bridge_volumes)):
        text = " ".join([script(service, "command") or "", script(service, "entrypoint") or "", *sorted(env_names(service)),
                         *sorted(volumes)])
        found = [m for m in SUPPLIED_PAIR_MARKERS if m in text]
        if found:
            errors.append(f"{label}: {name} still carries the supplied-certificate path ({', '.join(found)}); the managed "
                          "variants take only Caddy's certificate (use with-postgres-byo-cert for your own)")
    if env_value(broch, ACCESS_DOMAIN_ENV[0]) != ACCESS_DOMAIN_ENV[1]:
        errors.append(f"{label}: {broch_name} must set {ACCESS_DOMAIN_ENV[0]} to {ACCESS_DOMAIN_ENV[1]}, the .env value "
                      "Caddy and the bridge read")
for d in DDNS_DIRS:
    if ACCESS_IMPORT not in read(f"{REPO}/docker-compose/{d}/Caddyfile"):
        errors.append(f"{d}/Caddyfile: missing '{ACCESS_IMPORT}' (the Access certificate is never issued)")
# byo-cert has no DNS credential, so an Access site there could only fail its ACME order.
if ACCESS_IMPORT in read(f"{REPO}/docker-compose/with-postgres-byo-cert/Caddyfile"):
    errors.append("with-postgres-byo-cert/Caddyfile: imports the Access site, but byo-cert has no DNS credential")
byo = compose_services(read(f"{REPO}/docker-compose/with-postgres-byo-cert/docker-compose.yml"), "with-postgres-byo-cert")
if "10443" not in group_ids(byo.get("broch", {}) or {}, "with-postgres-byo-cert", "broch"):
    errors.append("with-postgres-byo-cert/docker-compose.yml: broch must have group_add 10443 for the supplied Access key")
if env_value(byo.get("broch", {}) or {}, ACCESS_DOMAIN_ENV[0]) != ACCESS_DOMAIN_ENV[1]:
    errors.append(f"with-postgres-byo-cert/docker-compose.yml: broch must set {ACCESS_DOMAIN_ENV[0]} to {ACCESS_DOMAIN_ENV[1]}")
if len(errors) == access_before:
    notes.append("Access writer + bridge identical in both copies and Caddy-only; env, init, group, mounts, Broch's Access domain and imports agree")


# --- 7. Shared network namespace: caddy and broch join a do-nothing netns service -----------------
# Caddy reaches broch on loopback, so broch trusts it as its proxy with no setting, and broch's port is
# reachable from nowhere else. The namespace belongs to a container that runs nothing: owned by caddy
# or broch instead, the site stays down after that container restarts until the stack is recreated.
# The compose boot test's Docker-daemon restart proves the shape survives a reboot; this keeps every
# compose file, Caddyfile and appliance auto-DNS renderer in that shape.
NETNS = "netns"
NETNS_JOIN = "service:netns"
NETNS_PORTS = {"80:80", "443:443", "443:443/udp"}
BROCH_URLS = "http://localhost:8080"
UPSTREAM = "reverse_proxy localhost:8080 {"
PUBLIC_IP_URL = "http://localhost:8080/internal/public-ip"
OLD_UPSTREAM = "broch:8080"
# Caddy's admin API can rewrite its whole config, and its default, localhost:2019, is reachable from
# broch in this namespace. Every Caddyfile keeps it on a socket in Caddy's own config volume.
ADMIN_LINE = "admin unix//config/caddy-admin.sock"
# It runs only `sleep`, as nobody, with no capabilities and a read-only root.
NETNS_FIXED = {"command": ["sleep", "infinity"], "user": "65534:65534", "cap_drop": ["ALL"], "read_only": True}
netns_images = set()
netns_before = len(errors)


def dependency_names(service, label, name):
    deps = service.get("depends_on")
    if isinstance(deps, dict):
        return set(deps)
    return {str(d) for d in sequence(deps, f"{label}: {name} depends_on")}


def admin_lines(text):
    """The active lines of a piece of Caddy config that name the admin option."""
    return [line.strip() for line in text.splitlines() if re.match(r'\s*"?admin"?(\s|$)', line)]


for d in ("with-postgres", "with-postgres-byo-cert", "with-postgres-external"):
    label = f"{d}/docker-compose.yml"
    services = compose_services(read(f"{REPO}/docker-compose/{d}/docker-compose.yml"), label)
    owner = services.get(NETNS)
    if not owner:
        errors.append(f"{label}: no `{NETNS}` service owns the network namespace caddy and broch share")
    else:
        if owner.get("network_mode") is not None:
            errors.append(f"{label}: {NETNS} must keep its own network (it owns the namespace)")
        if owner.get("restart") != "unless-stopped" or owner.get("init") is not True:
            errors.append(f"{label}: {NETNS} needs `restart: unless-stopped` (it comes back after a reboot) and "
                          "`init: true` (a stop does not wait out the 10 s timeout)")
        ports = {str(p) for p in sequence(owner.get("ports"), f"{label}: {NETNS} ports")}
        if ports != NETNS_PORTS:
            errors.append(f"{label}: {NETNS} publishes {sorted(ports)}, not {sorted(NETNS_PORTS)}")
        for field, want in NETNS_FIXED.items():
            if owner.get(field) != want:
                errors.append(f"{label}: {NETNS} must set `{field}: {want!r}`, not {owner.get(field)!r} "
                              "(keep the do-nothing owner the same in every copy)")
        netns_images.add(str(owner.get("image")))
    for name in ("caddy", "broch"):
        service = services.get(name) or {}
        if service.get("network_mode") != NETNS_JOIN:
            errors.append(f"{label}: {name} must use `network_mode: {NETNS_JOIN}`")
        if NETNS not in dependency_names(service, label, name):
            errors.append(f"{label}: {name} must depend on {NETNS}")
        for field in ("ports", "expose", "networks", "hostname"):
            if field in service:
                errors.append(f"{label}: {name} sets `{field}`, which a service in {NETNS}'s namespace cannot have")
    for name, service in services.items():
        if name != NETNS and service.get("ports"):
            errors.append(f"{label}: {name} publishes ports; only {NETNS} publishes them")
        if name != "caddy" and any(v.split(":", 1)[0] == "caddy_config" for v in short_volumes(service, label, name)):
            errors.append(f"{label}: {name} mounts caddy_config, which holds Caddy's admin socket; only caddy may")
    broch = services.get("broch") or {}
    if env_value(broch, "ASPNETCORE_URLS") != BROCH_URLS:
        errors.append(f"{label}: broch must listen on {BROCH_URLS} (loopback: caddy is its one client), "
                      f"not {env_value(broch, 'ASPNETCORE_URLS')!r}")
    if "API__TRUSTEDPROXYCIDRS" in env_names(broch):
        errors.append(f"{label}: broch sets API__TRUSTEDPROXYCIDRS; caddy is a loopback proxy, which broch "
                      "trusts by default, and a seed would also trust every other address in it")
    caddyfile = read(f"{REPO}/docker-compose/{d}/Caddyfile")
    if UPSTREAM not in caddyfile or OLD_UPSTREAM in caddyfile:
        errors.append(f"{d}/Caddyfile: the upstream must be `{UPSTREAM}`, with no `{OLD_UPSTREAM}`")
    # The global options block, plus the auto-DNS fragment it imports: a line anywhere else sets nothing.
    options = re.search(r"^\{\n(.*?)^\}", caddyfile, re.M | re.S)
    fragment = read(f"{REPO}/docker-compose/{d}/dynamic-dns.caddy") if d in DDNS_DIRS else ""
    found = admin_lines((options.group(1) if options else "") + fragment)
    if found != [ADMIN_LINE]:
        errors.append(f"{d}/Caddyfile: the global options must set `{ADMIN_LINE}` and no other admin address, "
                      f"found {found} (the default is TCP, reachable from broch)")
if len(netns_images) > 1:
    errors.append(f"the {NETNS} service's image differs between the compose files: {sorted(netns_images)}")
for d in DDNS_DIRS:
    if OLD_UPSTREAM in read(f"{REPO}/docker-compose/{d}/dynamic-dns.caddy"):
        errors.append(f"{d}/dynamic-dns.caddy: broch is at {PUBLIC_IP_URL}, not {OLD_UPSTREAM}")
for path in (f"{REPO}/bicep/azure-vm/cloud-init.yaml", CFN):
    text = read(path)
    if PUBLIC_IP_URL not in text or OLD_UPSTREAM in text:
        errors.append(f"{os.path.relpath(path, REPO)}: the auto-DNS renderer must fetch {PUBLIC_IP_URL} "
                      f"(caddy shares broch's namespace), with no `{OLD_UPSTREAM}`")
if len(errors) == netns_before:
    notes.append("caddy and broch share the netns namespace in every compose file; only netns publishes ports; "
                 "broch on loopback with no trusted-proxy seed; Caddyfiles and auto-DNS renderers use localhost:8080; "
                 "Caddy's admin API is on its Unix socket")


# --- 8. A hostname under on-broch.io: Broch's DNS snippet, the reload loop and the two volumes -------
# Section 6 holds caddy's start script the same in both copies. This holds the parts of it that must
# match something else, and what the script needs around it.
SITE_TLS_IMPORT = "import /etc/caddy/site-tls.caddy"
ACMEPROXY = re.compile(r"--with github\.com/caddy-dns/acmeproxy@v\d+\.\d+\.\d+(?=\s|$)")
PROVIDED_SCRIPT = (
    "echo 'import /etc/caddy/tls.caddy' > /etc/caddy/site-tls.caddy",
    r"printf '*.%s {\n\timport /etc/caddy/site-tls.caddy\n\tabort\n}\n'",
    "dns acmeproxy %s", "https://api.broch.io/api/provided-names/challenge", RESOLVERS, PROP_TIMEOUT,
    "credential=/run/broch-provided-name/credential", "hash=/run/broch-provided-name-hash/sha256",
    'rm -f "$$hash"', "caddy reload --config /etc/caddy/Caddyfile --force",
)
# Each volume has one writer, and no other service mounts either: a server that is broken into cannot
# plant a link where root writes, and nothing else reads the credential.
PROVIDED_VOLUMES = ("provided_name", "provided_name_hash")
PROVIDED_MOUNTS = {
    "broch": {"provided_name:/var/lib/broch/provided-name", "provided_name_hash:/var/lib/broch/provided-name-hash:ro"},
    "caddy": {"provided_name:/run/broch-provided-name:ro", "provided_name_hash:/run/broch-provided-name-hash"},
}
PROVIDED_ENV = {
    "API__PROVIDEDNAMERETRYSECRET": "${BROCH_PROVIDED_NAME_RETRY_SECRET:-}",
    "API__PROVIDEDNAMERECOVERYCODE": "${BROCH_PROVIDED_NAME_RECOVERY_CODE:-}",
    "API__PROVIDEDNAMERECOVERYLICENSEKEY": "${BROCH_PROVIDED_NAME_RECOVERY_LICENSE_KEY:-}",
}
provided_before = len(errors)
modules = set()
for d in DDNS_DIRS:
    label = f"{d}/docker-compose.yml"
    text = read(f"{REPO}/docker-compose/{d}/docker-compose.yml")
    declared = mapping(load_yaml(text, label).get("volumes") or {}, f"{label} volumes")
    services = compose_services(text, label)
    start = script(services.get("caddy") or {}, "command") or ""
    for part in PROVIDED_SCRIPT:
        if part not in start:
            errors.append(f"{label}: caddy's start script lacks `{part}` (a hostname under on-broch.io would get no certificate)")
    for name, service in services.items():
        mounts = {v for v in short_volumes(service, label, name) if v.split(":", 1)[0] in PROVIDED_VOLUMES}
        want = PROVIDED_MOUNTS.get(name, set())
        if mounts != want:
            errors.append(f"{label}: {name} mounts {sorted(mounts)} of the provided-name volumes, expected {sorted(want)}")
    for volume in PROVIDED_VOLUMES:
        if volume not in declared:
            errors.append(f"{label}: the volume {volume} is not declared")
    for key, value in PROVIDED_ENV.items():
        if env_value(services.get("broch") or {}, key) != value:
            errors.append(f"{label}: broch must set {key} to {value}")
    caddyfile = [line.strip() for line in read(f"{REPO}/docker-compose/{d}/Caddyfile").splitlines()]
    if SITE_TLS_IMPORT not in caddyfile or "import /etc/caddy/tls.caddy" in caddyfile:
        errors.append(f"{d}/Caddyfile: the site must `{SITE_TLS_IMPORT}`, never tls.caddy itself (the start script picks)")
    pinned = ACMEPROXY.findall(dockerfile_code(d))
    if len(pinned) != 1:
        errors.append(f"{d}/Caddy.Dockerfile: must compile in acmeproxy once, at a pinned version")
    modules.update(pinned)
if len(modules) > 1:
    errors.append(f"the Caddy.Dockerfiles pin different acmeproxy versions: {sorted(modules)}")
# The own-certificate stack's Caddy gets no certificate, so its server refuses such a hostname.
entrypoint = " ".join(map(str, sequence((byo.get("broch") or {}).get("entrypoint"), "with-postgres-byo-cert: broch entrypoint")))
if "*.on-broch.io)" not in entrypoint or 'exec dotnet Broch.Api.dll "$$@"' not in entrypoint:
    errors.append("with-postgres-byo-cert/docker-compose.yml: broch must refuse a hostname under on-broch.io, then start the server")
if len(errors) == provided_before:
    notes.append("on-broch.io hostnames: snippet, reload loop, volumes, settings and acmeproxy agree in both Caddy stacks; "
                 "the own-certificate stack refuses them")


# --- 9. The Compose installer: each provider it offers, and each setting it writes -------------------
# It copies the fragments and .env.example rather than typing them again, so what can drift is its table
# of providers and the names it sets.
INSTALLER_OWN = {"BROCH_WILDCARD_HOSTNAME", "BROCH_ACCESS_DOMAIN", "BROCH_PUBLIC_IP", "BROCH_PROVIDED_NAME_RETRY_SECRET",
                 "CADDY_ACME_EMAIL", "BROCH_MASTER_KEY", "POSTGRES_PASSWORD", "BROCH_VERSION"}
installer_before = len(errors)
INSTALLER = f"{REPO}/docker-compose/installer/install.py"
spec = importlib.util.spec_from_file_location("broch_installer", INSTALLER)
installer = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(installer)
offered = {fragment: frozenset(key for key, _, _ in settings) for _, fragment, settings in installer.PROVIDERS}
want_offered = {fragment: keys for fragment, (_, keys) in CATALOG.items()}
if offered != want_offered:
    errors.append(f"installer/install.py: PROVIDERS asks {({f: sorted(k) for f, k in offered.items()})}, but the fragments need "
                  f"{({f: sorted(k) for f, k in want_offered.items()})}")
installer_txt = read(INSTALLER)
for key in sorted(INSTALLER_OWN):
    if f'"{key}"' not in installer_txt or f"${{{key}:" not in read(WP):
        errors.append(f"installer/install.py: sets {key}, which with-postgres/docker-compose.yml must read by that name")
challenge = next(part for part in PROVIDED_SCRIPT if part.startswith("https://"))
if not installer.AVAILABILITY.startswith(challenge.removesuffix("challenge") + "availability?"):
    errors.append(f"installer/install.py: asks for a label at {installer.AVAILABILITY}, but Caddy's challenges go to {challenge}")
if len(errors) == installer_before:
    notes.append(f"the installer offers every fragment with its env keys, and its {len(INSTALLER_OWN)} other settings reach the stack")


# --- report ----------------------------------------------------------------------------------
for n in notes:
    print(f"OK: {n}")
if errors:
    print()
    for e in errors:
        print(f"::error::{e}")
    print(f"\nCaddy DNS-01 config DRIFT: {len(errors)} issue(s). caddy-tls/ is the single source; every "
          "target must select the fragment whose plugin + credential env keys match its provider "
          "(see the CATALOG / *_EXPECT tables in this script).")
    sys.exit(1)
print("OK: one canonical tls source; every target selects the correct fragment; tuning policy intact.")
sys.exit(0)
