#!/usr/bin/env python3
"""Deploy-surface lint: structural invariants that keep redeploys into a dirty
environment safe and customer-facing templates clean. Almost every rule encodes a
property whose loss once produced (or would produce) a real "deploy fails / silently
loses state" incident class:

  R1a  CloudFormation Secrets Manager names are salted with the stack incarnation
       UUID (AWS::StackId), so a delete+redeploy or rollback-retry never collides
       with a secret a previous incarnation left behind: the retained ones (master
       key, Local password) stay live, and a name that a recovery window still
       holds would collide the same way.
  R1b  The azure-vm template keeps the region-salted Key Vault name derivation and
       the explicit soft-delete recover pre-pass (kv-recover.bicep), so recreating
       a resource group of the same name+region recovers its vault ghosts.
  R3a  The azure-vm data disk is unconditional: attached in every database mode
       (it persists the TLS cert store, not just the Local database), never gated
       back behind databaseMode and never assembled via a conditional
       storageProfile union() whose non-Local branch would present a
       zero-data-disks desired state.
  R3b  Every docker-compose stack maps Caddy's /data to a NAMED volume, so issued
       certificates survive container recreation instead of re-requesting against
       Let's Encrypt's duplicate-certificate rate limit.
  R4   The master key is never a template default: the azure-vm brochMasterKey
       parameter has no default, so a redeploy can never silently proceed with a key that
       does not match the database it reuses. The aws-vm BrochMasterKey defaults to
       empty only, which GENERATES the key into its Secrets Manager secret: the
       secret stores the parameter when set and otherwise runs the one pinned
       generator (a changed generator could re-mint the key of every generated-key
       stack on its next update), keeps its Name (a rename replaces it), is
       retained on replacement and on stack delete (the final snapshots a delete
       leaves are unreadable without it), and the
       SnapshotRestoreRequiresMasterKey Rule requires the key for the deploy known to
       reuse a database (a Local snapshot restore). LocalDbPasswordSecret keeps its
       Name and is retained on replacement and on stack delete too: that restore also
       needs the Local database password. The instance role reads only this stack's
       salted secrets, and in ExistingServer mode the first boot deletes the
       database admin password secret after its carve (every container can reach the
       role); the role may delete that one secret only, and it and the broch role's
       password secret stay exactly as they are.
  EMAIL The Let's Encrypt email is required everywhere: the azure-vm acmeEmail has
       no default and a @minLength, the aws-vm AcmeEmail has no Default and an
       AllowedPattern that rejects '', and every compose file whose Caddyfile uses
       it passes it as ${CADDY_ACME_EMAIL:?...}. Caddy refuses an empty email, so a
       blank value would leave the appliance with no TLS and no auto-DNS records.
  META The aws-vm templates carry no tooling telemetry markers (AWSToolsMetrics):
       authoring tools can insert them, and they would ship in every customer template.
  PIN  Broch image references pin the exact version in scripts/BROCH_VERSION and
       are never :latest (a floating tag would roll a recreated box across an
       irreversible EF-migration boundary). Delegates the per-site sync check to
       bump-broch-version.py --check (the pin catalog's single source of truth)
       and additionally sweeps for off-catalog image references. A broch-caddy
       image reference outside a comment names the release line of that pin
       (X.Y), never :latest, no tag or an X.Y.Z: :latest would bring a later
       release's Caddy build.
  ZONE No hard-coded availability zone anywhere in the deploy surface: a pinned
       zone deploys fine for us and then fails (capacity/unsupported zone) or
       silently mis-places a data volume for a customer account/region that
       cannot satisfy it. Zones must come from a parameter/variable or a dynamic
       lookup, never a literal.
  AUTH No deploy target (compose and its .env.example, VM) sends broch an
       Authentication setting, in any case, in the env (__) or colon form. Broch
       reads its identity provider only from the configuration stored in the app
       and ignores those settings, so a template field for one would do nothing:
       sign-in is set up in the app, with the one-time setup token.
  DNSRG The azure-vm template hands Caddy the Azure DNS zone's resource group
       through checkedDnsZoneResourceGroup, a fail() guard that refuses a blank one
       at preflight when either Azure DNS provider is selected: Caddy can't issue
       the certificate without it, so the deployment would succeed with a VM that
       never serves TLS.
  AMI  The aws-vm UbuntuAmi default pins a Canonical release serial, never the
       stable/current alias: CloudFormation re-resolves SSM parameters on every
       stack update, so the alias turned any update after a new Ubuntu image into
       an instance replacement (a rollback, since the old instance holds the data volume the new
       instance cannot attach).

Usage: deploy-lint.py [--root DIR]     (default: the repo containing this script)
Output: one line per violation, "RULE path:line message"; exit 1 on any violation.
Stdlib only.
"""

import argparse
import json
import os
import re
import subprocess
import sys

violations = []


def aws_templates(root: str):
    """Canonical source plus every published generated variant."""
    base = "cloudformation/aws-vm"
    manifest = os.path.join(root, base, "published_variants.yaml")
    try:
        with open(manifest, encoding="utf-8") as fh:
            entries = json.load(fh)
    except (OSError, ValueError) as exc:
        violate("LINT", manifest, 1, f"invalid variant manifest: {exc}")
        return [f"{base}/template.yaml"]
    return [f"{base}/template.yaml"] + [
        f"{base}/dist/template-{e['auth'].lower()}-{e['db'].lower()}-{e['dns'].lower()}.yaml"
        for e in entries
    ]


def violate(rule: str, path: str, line: int, message: str) -> None:
    """Record one violation in the canonical 'RULE path:line message' shape."""
    violations.append(f"{rule} {path}:{line} {message}")


def read_lines(root: str, rel: str):
    """Read root/rel as a line list; a missing expected file is itself a violation."""
    try:
        with open(os.path.join(root, rel), encoding="utf-8") as f:
            return f.read().splitlines()
    except FileNotFoundError:
        violate("LINT", rel, 1, "expected file is missing")
        return None


# The CANONICAL salt expression — !Select index 2 of the StackId split (the incarnation
# UUID). A looser check (any AWS::StackId mention) would pass !Select [1, ...], which
# resolves to the stack NAME segment and defeats the uniqueness guarantee entirely.
STACK_ID_SALT = re.compile(r"!Select\s*\[\s*2\s*,\s*!Split\s*\[.*AWS::StackId")


def rule_r1a(root: str) -> None:
    """Every AWS::SecretsManager::Secret with an explicit Name must salt it with
    the AWS::StackId incarnation UUID. (A secret with NO Name gets a
    CloudFormation-generated unique name — also ghost-safe, so only explicit
    names are checked.)"""
    for dirpath, _dirs, files in os.walk(os.path.join(root, "cloudformation")):
        for fn in files:
            if not fn.endswith((".yaml", ".yml")):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), root)
            lines = read_lines(root, rel)
            if lines is None:
                continue
            for i, line in enumerate(lines):
                if "Type: AWS::SecretsManager::Secret" not in line:
                    continue
                indent = len(line) - len(line.lstrip())
                # The resource block: from the Type line to the next line at an
                # indent shallower than the Type line (the next resource / section).
                start = i
                end = len(lines)
                for j in range(i + 1, len(lines)):
                    stripped = lines[j].strip()
                    if (stripped and not stripped.startswith("#")
                            and len(lines[j]) - len(lines[j].lstrip()) < indent):
                        end = j
                        break
                block = lines[start:end]
                has_name = any(re.match(r"\s*Name:", b) for b in block)
                if has_name and not any(STACK_ID_SALT.search(b) for b in block):
                    violate("R1a", rel, start + 1,
                            "SecretsManager secret has an explicit Name without the "
                            "AWS::StackId incarnation salt — a delete+redeploy or "
                            "rollback-retry will collide with a secret the previous "
                            "incarnation left behind (a retained one, or one still in its "
                            "recovery window)")


def rule_r1b(root: str) -> None:
    """Azure vault ghosts: region-salted vault names + the kv-recover pre-pass stay."""
    rel = "bicep/azure-vm/main.bicep"
    lines = read_lines(root, rel)
    if lines is None:
        return
    text = "\n".join(lines)
    if "uniqueString(resourceGroup().id, vmName, location)" not in text:
        violate("R1b", rel, 1,
                "Key Vault name derivation lost its region salt "
                "(uniqueString(resourceGroup().id, vmName, location)) — a cross-region "
                "recreate would collide with the old region's vault ghost")
    if "kv-recover.bicep" not in text:
        violate("R1b", rel, 1,
                "the kv-recover.bicep soft-delete recover pre-pass is no longer referenced — "
                "same-name/same-region recreation will fail on soft-deleted vaults")


def rule_r3a(root: str) -> None:
    """azure-vm data disk is unconditional (every mode), attach + mounts ungated."""
    rel = "bicep/azure-vm/main.bicep"
    lines = read_lines(root, rel)
    if lines is not None:
        disk_decl = [i for i, l in enumerate(lines) if "'Microsoft.Compute/disks@" in l]
        if not disk_decl:
            violate("R3a", rel, 1, "no managed data-disk resource found — the persistent "
                                   "cert-store/database disk is gone")
        for i in disk_decl:
            if re.search(r"=\s*if\s*\(", lines[i]):
                violate("R3a", rel, i + 1,
                        "the data disk resource is conditional again — it must exist in "
                        "EVERY database mode (it persists the TLS cert store, not just "
                        "the Local database)")
        for i, line in enumerate(lines):
            if "storageProfile" in line and "union(" in line:
                violate("R3a", rel, i + 1,
                        "storageProfile is assembled with union() again — the non-Local "
                        "branch would declare a dataDisks-less desired state and a "
                        "mode-flip redeploy would detach the data disk")
        if not any("dataDisks:" in l for l in lines):
            violate("R3a", rel, 1, "no dataDisks attachment found — the data disk is "
                                   "created but never attached")
    rel = "bicep/azure-vm/cloud-init.yaml"
    lines = read_lines(root, rel)
    if lines is not None:
        for i, line in enumerate(lines):
            if re.search(r'"__LOCAL_DB__"\s*=\s*"true"', line):
                violate("R3a", rel, i + 1,
                        "disk/mount handling is gated on __LOCAL_DB__ equality again — "
                        "the data disk mount and its fail-closed guards must run in "
                        "every database mode (only the != connstring gate is legitimate)")


def rule_r3b(root: str) -> None:
    """Every compose stack maps Caddy's /data to a named volume (cert persistence)."""
    base = os.path.join(root, "docker-compose")
    if not os.path.isdir(base):
        violate("LINT", "docker-compose", 1, "expected directory is missing")
        return
    named = re.compile(r"^\s*-\s*[A-Za-z0-9_]+:/data(\s|$|:ro|:rw)")
    bind = re.compile(r"^\s*-\s*[./~].*:/data(\s|$)")
    for entry in sorted(os.listdir(base)):
        rel = os.path.join("docker-compose", entry, "docker-compose.yml")
        if not os.path.isfile(os.path.join(root, rel)):
            continue
        lines = read_lines(root, rel)
        if lines is None:
            continue
        if not any(named.match(l) for l in lines):
            violate("R3b", rel, 1,
                    "Caddy's /data is not mapped to a named volume — issued certificates "
                    "die with the container and recreation re-requests against Let's "
                    "Encrypt's duplicate-certificate rate limit")
        for i, l in enumerate(lines):
            if bind.match(l):
                violate("R3b", rel, i + 1,
                        "/data is bind-mounted instead of using a named volume")


# R4's ExistingServer pins (aws-vm template), comment and blank lines aside. Every container on the
# instance can reach the instance role, so the first boot deletes the database admin password secret
# after its carve; the role reads only this stack's salted secrets and may delete only that one.
_SECRET_ARN = '"arn:${AWS::Partition}:secretsmanager:${AWS::Region}:${AWS::AccountId}:secret:${AWS::StackName}-${Salt}'
_SALT = '- Salt: !Select [2, !Split ["/", !Ref "AWS::StackId"]]'
READ_BROCH_SECRETS = [
    "          PolicyDocument:",
    '            Version: "2012-10-17"',
    "            Statement:",
    "              - Effect: Allow",
    "                Action: secretsmanager:GetSecretValue",
    "                Resource: !Sub",
    f'                  - {_SECRET_ARN}/broch-*"',
    f"                  {_SALT}",
    "              - !If",
    "                - IsExistingServer",
    "                - Effect: Allow",
    "                  Action: secretsmanager:DeleteSecret",
    "                  Resource: !Sub",
    f'                    - {_SECRET_ARN}/broch-db-admin-password-??????"',
    f"                    {_SALT}",
    "                - !Ref AWS::NoValue",
]
ADMIN_PASSWORD_SECRET = [
    "    Type: AWS::SecretsManager::Secret",
    "    Condition: IsExistingServer",
    "    Metadata: { cfn-lint: { config: { ignore_checks: [W1030] } } }",
    "    Properties:",
    "      Name: !Sub",
    '        - "${AWS::StackName}-${Salt}/broch-db-admin-password"',
    f"        {_SALT}",
    "      SecretString: !Ref DbAdminPassword",
]
ROLE_PASSWORD_SECRET = [
    "    Type: AWS::SecretsManager::Secret",
    "    Condition: IsExistingServer",
    "    Properties:",
    "      Name: !Sub",
    '        - "${AWS::StackName}-${Salt}/broch-role-password"',
    f"        {_SALT}",
    "      Description: Password for the least-privilege broch role carved onto the existing server.",
    "      GenerateSecretString:",
    "        PasswordLength: 32",
    "        ExcludePunctuation: true",
]


def rule_r4(root: str) -> None:
    """Master-key parameters are required — no default in any marketplace template."""
    # bicep: the master-key param line must not carry a default.
    rel = "bicep/azure-vm/main.bicep"
    lines = read_lines(root, rel)
    if lines is not None:
        found = False
        for i, line in enumerate(lines):
            m = re.match(r"\s*param\s+brochMasterKey\s+string(.*)", line)
            if m:
                found = True
                if "=" in m.group(1):
                    violate("R4", rel, i + 1,
                            "master-key param brochMasterKey has a default — it must be "
                            "required so a redeploy can never silently run with a key "
                            "that does not match the reused database")
        if not found:
            violate("R4", rel, 1, "no master-key param found (brochMasterKey)")
    # cloudformation: BrochMasterKey defaults to "" (generate), never to a value, and the
    # generate-or-store secret around it keeps its shape.
    for rel in aws_templates(root):
        lines = read_lines(root, rel)
        if lines is None:
            continue

        def block(name: str):
            """(first line index, lines) of the 2-space-indented entry `name:` — bounded by the
            next entry at the same indent, not a fixed window (Description text in this repo
            regularly runs longer than a dozen lines) — or (None, [])."""
            for i, line in enumerate(lines):
                if re.match(rf"  {name}:\s*$", line):
                    end = next((j for j in range(i + 1, len(lines)) if re.match(r"  \S", lines[j])), len(lines))
                    return i, lines[i + 1:end]
            return None, []

        start, param = block("BrochMasterKey")
        if start is None:
            violate("R4", rel, 1, "no BrochMasterKey parameter found")
            continue
        for j, line in enumerate(param, start + 2):
            if re.match(r"\s+Default:", line) and not re.fullmatch(r'\s+Default: ""\s*', line):
                violate("R4", rel, j, "BrochMasterKey defaults to a value — it may only default to "
                                      'empty ("", which generates the key)')
        start, secret = block("MasterKeySecret")
        required = (
            ("    UpdateReplacePolicy: Retain", "is not retained on replacement (a replaced "
             "secret generates a new key)"),
            ("    DeletionPolicy: Retain", "is not retained on stack delete (the final RDS/EBS "
             "snapshots a delete leaves can't be decrypted without the key)"),
            ('        - "${AWS::StackName}-${Salt}/broch-master-key"', "changed its Name (Name is "
             "immutable: a rename replaces the secret, and a replacement generates a new key)"),
            ('      SecretString: !If [HasMasterKey, !Ref BrochMasterKey, !Ref "AWS::NoValue"]',
             "does not store BrochMasterKey when it is set"),
            ("        - { PasswordLength: 64, ExcludePunctuation: true }",
             "does not generate with the pinned generator — changing it can re-mint the key of "
             "every generated-key stack on its next update"),
        )
        if start is None:
            violate("R4", rel, 1, "no MasterKeySecret resource found")
        else:
            for text, why in required:
                if text not in secret:
                    violate("R4", rel, start + 1, f"MasterKeySecret {why}")
        text = "\n".join(lines)
        if 'HasMasterKey: !Not [!Equals [!Ref BrochMasterKey, ""]]' not in text:
            violate("R4", rel, 1, "the HasMasterKey condition no longer tests BrochMasterKey for empty")
        # The Local database password: a snapshot restore needs it as much as the master key.
        start, local_pw = block("LocalDbPasswordSecret")
        if start is None:
            violate("R4", rel, 1, "no LocalDbPasswordSecret resource found")
        else:
            for text, why in (
                ("    DeletionPolicy: Retain", "is not retained on stack delete (restoring the Local data "
                 "volume's final snapshot needs that password)"),
                ("    UpdateReplacePolicy: Retain", "is not retained on replacement (a replaced secret "
                 "generates a new password, which the data directory was never initialised with)"),
                ('        - "${AWS::StackName}-${Salt}/broch-local-db-password"', "changed its Name (a rename "
                 "replaces the secret, and the replacement generates a new password)"),
            ):
                if text not in local_pw:
                    violate("R4", rel, start + 1, f"LocalDbPasswordSecret {why}")
        # The setup token: render-secrets.sh copies it into .env at first boot only, so a changed
        # generator (or a rename) would re-mint the stored value on the next stack update while the
        # instance keeps the old one, and the token the operator reads would not work.
        start, token = block("SetupTokenSecret")
        if start is None:
            violate("R4", rel, 1, "no SetupTokenSecret resource found")
        else:
            for text, why in (
                ('        - "${AWS::StackName}-${Salt}/broch-setup-token"', "changed its Name (a rename "
                 "replaces the secret, and the replacement generates a value the instance never read)"),
                ("      GenerateSecretString: { PasswordLength: 44, ExcludePunctuation: true }",
                 "does not generate with the pinned generator — changing it re-mints the token on the "
                 "next stack update, while the instance keeps the one it read at first boot"),
            ):
                if text not in token:
                    violate("R4", rel, start + 1, f"SetupTokenSecret {why}")
        # ExistingServer: every container can reach the instance role, so the instance deletes the
        # database admin password secret after the first boot's carve. The role reads only this
        # stack's salted secrets and may delete only that one; the carve runs once, so the broch
        # role's password secret must stay as it is (a new Name or generator mints a password the role
        # lacks), and so must the deleted secret's resource (any change to it fails every update).
        # Each piece is pinned whole, comment lines aside, so an added Resource, Action or property
        # fails as surely as a changed one, and a pinned text that survives only in a comment does not
        # count. Only grants spelled secretsmanager:<Action> are checked outside the policy.
        code = [(i, l) for i, l in enumerate(lines) if not l.lstrip().startswith("#")]
        policy_at = next((i for i, l in code if l == "        - PolicyName: read-broch-secrets"), None)
        policy_end = next((i for i, l in code if policy_at is not None and i > policy_at
                           and re.match(r"        - PolicyName:|  \S", l)), len(lines))
        policy = [l for i, l in code if policy_at is not None and policy_at < i < policy_end and l.strip()]
        if policy != READ_BROCH_SECRETS:
            violate("R4", rel, (policy_at or 0) + 1,
                    "the instance role's read-broch-secrets policy is not exactly: read this stack's salted "
                    "broch-* secrets, and in ExistingServer only, delete the database admin password secret")
        for i, l in code:
            if policy_at is not None and policy_at <= i < policy_end:
                continue
            for action in re.findall(r"secretsmanager:([A-Za-z*?]+)", l):
                if action != "GetSecretValue":
                    violate("R4", rel, i + 1, f"secretsmanager:{action} is granted outside read-broch-secrets: "
                            "the instance role may delete only the database admin password secret")
        delete = 'aws --region "${AWS::Region}" secretsmanager delete-secret --secret-id "$admin_secret" ' \
                 "--force-delete-without-recovery"
        if not any(delete in l for _, l in code):
            violate("R4", rel, 1, "the ExistingServer carve no longer deletes the database admin password "
                    "secret, which every container on the instance could then read")
        for name, pinned, why in (
            ("DbAdminPasswordSecret", ADMIN_PASSWORD_SECRET, "changed (the first boot deletes this secret "
             "by its Name, so any later change to the resource fails every ExistingServer stack update)"),
            ("BrochRolePasswordSecret", ROLE_PASSWORD_SECRET, "changed (the carve sets this password once, at "
             "the first boot: a rename or another generator mints a password the role on the server lacks)"),
        ):
            start, secret = block(name)
            if start is None or [l for l in secret if l.strip() and not l.lstrip().startswith("#")] != pinned:
                violate("R4", rel, (start or 0) + 1, f"{name} is missing or {why}")
        start, rule = block("SnapshotRestoreRequiresMasterKey")
        if start is None or not any("DataVolumeSnapshotId" in l for l in rule) \
                or not any('Assert: !Not [!Equals [!Ref BrochMasterKey, ""]]' in l for l in rule):
            violate("R4", rel, (start or 0) + 1, "the SnapshotRestoreRequiresMasterKey Rule no longer "
                                                 "requires BrochMasterKey for a DataVolumeSnapshotId restore")


def rule_email(root: str) -> None:
    """The Let's Encrypt email is required on every target that can hand it to Caddy."""
    why = ("a blank email crash-loops Caddy (Auto) or stops the shared compose (every mode) "
           "-- no TLS, no auto-DNS records, an unreachable appliance")
    # bicep: acmeEmail has no default and a @minLength(>=1) decorator above it.
    rel = "bicep/azure-vm/main.bicep"
    lines = read_lines(root, rel)
    if lines is not None:
        for i, line in enumerate(lines):
            m = re.match(r"\s*param\s+acmeEmail\s+string(.*)", line)
            if not m:
                continue
            if "=" in m.group(1):
                violate("EMAIL", rel, i + 1, f"acmeEmail has a default -- it must be required; {why}")
            decorators = []
            for j in range(i - 1, -1, -1):
                if not lines[j].lstrip().startswith("@"):
                    break
                decorators.append(lines[j])
            if not any(re.match(r"\s*@minLength\(\s*[1-9]\d*\s*\)", d) for d in decorators):
                violate("EMAIL", rel, i + 1, f"acmeEmail lost its @minLength -- '' would pass ARM validation; {why}")
            break
        else:
            violate("EMAIL", rel, 1, "no acmeEmail param found")
    # cloudformation: the AcmeEmail block has no Default, and its AllowedPattern rejects ''.
    for rel in aws_templates(root):
        lines = read_lines(root, rel)
        if lines is None:
            continue
        for i, line in enumerate(lines):
            if not re.match(r"  AcmeEmail:\s*$", line):
                continue
            pattern = None
            for j in range(i + 1, len(lines)):
                if re.match(r"  \S", lines[j]):  # next parameter block
                    break
                if re.match(r"\s+Default:", lines[j]):
                    violate("EMAIL", rel, j + 1, f"AcmeEmail has a Default -- it must be required; {why}")
                p = re.match(r"\s+AllowedPattern:\s*(['\"])(.*)\1\s*$", lines[j])
                if p:
                    pattern = p.group(2)
            if pattern is None:
                violate("EMAIL", rel, i + 1, "AcmeEmail has no quoted AllowedPattern -- '' would be accepted")
            else:
                try:
                    if re.fullmatch(pattern, ""):
                        violate("EMAIL", rel, i + 1, f"AcmeEmail's AllowedPattern accepts '' -- {why}")
                except re.error as exc:  # CFN patterns are Java regex; keep this one portable
                    violate("EMAIL", rel, i + 1, f"AcmeEmail's AllowedPattern is not checkable ({exc})")
            break
        else:
            violate("EMAIL", rel, 1, "no AcmeEmail parameter found")
    # compose: every stack whose Caddyfile reads the email must refuse to start while it is blank
    # -- keyed on the Caddyfile, so deleting the compose line (or a list-form entry) is caught too.
    base = os.path.join(root, "docker-compose")
    for entry in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        caddyfile = os.path.join(root, "docker-compose", entry, "Caddyfile")
        rel = os.path.join("docker-compose", entry, "docker-compose.yml")
        if not os.path.isfile(caddyfile) or not os.path.isfile(os.path.join(root, rel)):
            continue
        with open(caddyfile, encoding="utf-8") as fh:
            if not any(re.match(r"\s*email\s+\{env\.CADDY_ACME_EMAIL\}", l) for l in fh):
                continue
        lines = read_lines(root, rel) or []
        if not any("${CADDY_ACME_EMAIL:?" in l for l in lines):
            violate("EMAIL", rel, 1, f"its Caddyfile uses CADDY_ACME_EMAIL but compose does not "
                                     f"${{...:?}}-require it -- {why}")


def rule_meta(root: str) -> None:
    """No authoring-tool telemetry marker in any aws-vm template (canonical + variants)."""
    for rel in aws_templates(root):
        lines = read_lines(root, rel)
        for i, line in enumerate(lines or []):
            if "AWSToolsMetrics" in line:
                violate("META", rel, i + 1, "tooling telemetry marker in a customer template -- remove it")


def uncommented_lines(root: str, rel: str):
    """The file's lines with comments blanked: `#` everywhere, plus `//` and `/* */` in
    Bicep (only there -- a shell glob like `lists/*` in cloud-init is not a comment
    opener). Blanked, not dropped, so an index is still the file's line number - 1."""
    lines = read_lines(root, rel)
    if lines is None:
        return None
    if rel.endswith(".bicep"):
        text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), "\n".join(lines), flags=re.S)
        lines = ["" if line.lstrip().startswith("//") else line for line in text.split("\n")]
    return ["" if line.lstrip().startswith("#") else line for line in lines]


def rule_auth(root: str) -> None:
    """No target sends broch an Authentication setting."""
    # Broch reads its identity provider only from the configuration stored in the app and ignores
    # every Authentication setting, so a template that sends one offers the customer a field that
    # does nothing. Sign-in is set up in the app, unlocked with the one-time setup token.
    # Broch reads configuration keys case-insensitively, in the env (__) or the colon form; the
    # colon form needs a key after it, so a prose "Authentication: ..." is not a setting. Every file
    # must exist, the built AWS variants included, as for the other rules: a missing one is a LINT
    # violation, so a rename cannot silently empty the rule.
    compose = "docker-compose"
    if os.path.isdir(os.path.join(root, compose)):
        variants = [e for e in sorted(os.listdir(os.path.join(root, compose)))
                    if os.path.isfile(os.path.join(root, compose, e, "docker-compose.yml"))]
        if not variants:
            violate("LINT", compose, 1, "no docker-compose.yml found under it")
    else:
        violate("LINT", compose, 1, "expected directory is missing")
        variants = []
    surface = [f"{compose}/{v}/{name}" for v in variants for name in ("docker-compose.yml", ".env.example")]
    surface += ["bicep/azure-vm/main.bicep", "bicep/azure-vm/cloud-init.yaml"]
    surface += aws_templates(root)
    key = re.compile(r"\bauthentication(__|:(?=\S))", re.I)
    for rel in surface:
        for i, line in enumerate(uncommented_lines(root, rel) or []):
            if key.search(line):
                violate("AUTH", rel, i + 1, "sends broch an Authentication setting, which broch ignores -- "
                                            "sign-in is set up in the app; remove it")


def rule_dnsrg(root: str) -> None:
    """azure-vm: the Azure DNS zone's resource group reaches cloud-init only through its preflight guard."""
    rel = "bicep/azure-vm/main.bicep"
    live = uncommented_lines(root, rel)
    if live is None:
        return
    why = "a blank resource group deploys a VM whose Caddy can't issue the certificate"
    # cloud-init reads the resource group through the guard, which keeps the guard wired in.
    if not any(re.search(r"^\s+\['__AZURE_DNS_RESOURCE_GROUP__',\s*checkedDnsZoneResourceGroup\]", line)
               for line in live):
        token = next((i + 1 for i, line in enumerate(live) if "__AZURE_DNS_RESOURCE_GROUP__" in line), 1)
        violate("DNSRG", rel, token,
                f"__AZURE_DNS_RESOURCE_GROUP__ is not filled from checkedDnsZoneResourceGroup -- the preflight "
                f"guard is bypassed and {why}")
    # The guard: a params-only variable that fail()s when an Azure DNS provider is selected with a blank
    # resource group. ARM evaluates it at preflight, before any resource exists. The declaration runs to
    # its else line (`: dnsZoneResourceGroup`); inline // comments dropped. No negation is allowed: a `!`
    # could invert the blank test.
    guard = next((i for i, line in enumerate(live) if line.startswith("var checkedDnsZoneResourceGroup =")), None)
    end = next((i for i in range(guard, len(live)) if re.match(r"\s*:", live[i])), None) \
        if guard is not None else None
    body = [re.sub(r"\s*//.*", "", line) for line in live[guard:end + 1]] if end is not None else []
    cond = " ".join(body[:-1])
    if not (body and "!" not in cond and re.search(r"\busesAzureDns\b", cond)
            and re.search(r"\bempty\(trim\(dnsZoneResourceGroup\)\)", cond)
            and re.search(r"\?\s*fail\(", cond) and re.fullmatch(r"\s*:\s*dnsZoneResourceGroup\s*", body[-1])):
        violate("DNSRG", rel, guard + 1 if guard is not None else 1,
                "checkedDnsZoneResourceGroup must fail() when usesAzureDns and dnsZoneResourceGroup is blank, "
                f"and otherwise yield dnsZoneResourceGroup -- else {why}")
    # ...and usesAzureDns must select exactly the Azure DNS providers. Pinned whole (whitespace aside):
    # a flipped comparison or a negation would otherwise slip past and silently skip the guard.
    expected = "var usesAzureDns = dnsProvider == 'AzureDns' || dnsProvider == 'AzureDnsServicePrincipal'"
    uses = next((i for i, line in enumerate(live) if line.startswith("var usesAzureDns =")), None)
    if uses is None or " ".join(re.sub(r"\s*//.*", "", live[uses]).split()) != expected:
        violate("DNSRG", rel, uses + 1 if uses is not None else 1,
                f"usesAzureDns must read `{expected[len('var usesAzureDns = '):]}` -- else the "
                f"checkedDnsZoneResourceGroup guard skips an Azure DNS provider, and {why}")


BROCH_IMAGE = re.compile(r"ghcr\.io/broch-io/broch:([A-Za-z0-9._-]+)")
# Tagged or not (an untagged use pulls :latest); not a longer name such as broch-caddy-x.
CADDY_IMAGE = re.compile(r"ghcr\.io/broch-io/broch-caddy(?![\w-])(?::([A-Za-z0-9._-]*))?")
COMMENT = re.compile(r"(?:^|(?<=\s))#")


def rule_pin(root: str) -> None:
    """Exact version pins: bump-broch-version --check + an off-catalog :latest sweep."""
    # The per-site sync check is owned by bump-broch-version.py (its SITES catalog
    # fails loudly if a pin moves or stops matching) — run it, don't duplicate it.
    result = subprocess.run(
        [sys.executable, os.path.join(root, "scripts", "bump-broch-version.py"), "--check"],
        capture_output=True, text=True, env={**os.environ, "REPO_ROOT": root},
    )
    if result.returncode != 0:
        out = (result.stdout + result.stderr).strip().replace("\n", " | ")
        violate("PIN", "scripts/BROCH_VERSION", 1, f"bump-broch-version.py --check failed: {out}")

    # Sweep for image references the catalog does not know about: any literal
    # ghcr.io/broch-io/broch:<tag> in the deploy surface must be the pinned version
    # (and never latest), and any ghcr.io/broch-io/broch-caddy reference its release line.
    try:
        with open(os.path.join(root, "scripts", "BROCH_VERSION"), encoding="utf-8") as f:
            pinned = f.read().strip()
    except FileNotFoundError:
        violate("PIN", "scripts/BROCH_VERSION", 1, "missing — it is the pin's single source of truth")
        return
    line_pin = ".".join(pinned.split(".")[:2])
    for top in ("bicep", "cloudformation", "docker-compose"):
        for dirpath, _dirs, files in os.walk(os.path.join(root, top)):
            for fn in files:
                if not fn.endswith((".bicep", ".yaml", ".yml", ".json")):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, fn), root)
                lines = read_lines(root, rel)
                if lines is None:
                    continue
                for i, line in enumerate(lines):
                    for m in BROCH_IMAGE.finditer(line):
                        tag = m.group(1)
                        if tag == "latest":
                            violate("PIN", rel, i + 1,
                                    "broch image floats on :latest — a recreate would "
                                    "silently roll the box across an EF-migration boundary")
                        elif tag != pinned:
                            violate("PIN", rel, i + 1,
                                    f"broch image pinned to {tag}, but scripts/BROCH_VERSION "
                                    f"is {pinned} — bump with scripts/bump-broch-version.py")
                    # Comments may name the image; anything else that names it is a use, and an
                    # untagged use pulls :latest. A comment is a `#` at the start or after
                    # whitespace (YAML's rule, so `https://…#x` stays code) or a whole `//` line.
                    if line.lstrip().startswith("//"):
                        continue
                    code = COMMENT.split(line, 1)[0]
                    for m in CADDY_IMAGE.finditer(code):
                        tag = m.group(1)
                        if tag != line_pin:
                            named = (f":{tag}" if tag else "no tag (so :latest)" if tag is None
                                     else "a tag this check cannot read")
                            violate("PIN", rel, i + 1,
                                    f"broch-caddy image names {named}, but the templates pin the "
                                    f"release line of scripts/BROCH_VERSION ({pinned}), "
                                    f"broch-caddy:{line_pin}, so a later release's Caddy never "
                                    "reaches this install — bump with scripts/bump-broch-version.py")


# A literal AWS availability zone, e.g. us-east-1a / eu-central-1b (an AZ is a
# region name plus a trailing letter). Quoted or bare; may be terminated by a
# comma or a closing bracket (inline lists) as well as whitespace/end-of-line.
AWS_AZ_LITERAL = re.compile(r"""["']?[a-z]{2}(?:-[a-z]+)+-\d[a-f]["']?\s*(?:$|,|\])""")
# Property/attribute shapes that ASSIGN an availability zone.
CFN_AZ_KEY = re.compile(r"^\s*AvailabilityZone\w*\s*:")
# bicep: a zones property with a literal array pins Azure zone indices ('1'/'2'/'3').
BICEP_ZONES_LITERAL = re.compile(r"^\s*zones\s*:\s*\[\s*'")


def rule_zone(root: str) -> None:
    """No hard-coded availability zone in any deploy target — zones must come from
    a parameter or a dynamic lookup (!Ref / !GetAZs), never a literal, so a
    template never assumes a zone a customer account/region can't place
    resources in."""
    for top, exts in (("cloudformation", (".yaml", ".yml")),
                      ("bicep", (".bicep",))):
        for dirpath, _dirs, files in os.walk(os.path.join(root, top)):
            for fn in files:
                if not fn.endswith(exts):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, fn), root)
                lines = read_lines(root, rel)
                if lines is None:
                    continue
                hardcoded = ("availability zone is hard-coded — take it from a "
                             "parameter/variable or a dynamic lookup so the template "
                             "never assumes a zone the target account/region can't place")
                for i, line in enumerate(lines):
                    code = line.split("#", 1)[0].split("//", 1)[0]
                    if CFN_AZ_KEY.match(code):
                        value = code.split(":", 1)[1].strip()
                        if AWS_AZ_LITERAL.search(value):
                            violate("ZONE", rel, i + 1, hardcoded)
                        elif value in ("", "[", "|", ">", ">-", "|-"):
                            # The value continues on the following, deeper-indented
                            # lines (YAML block list / block scalar / open inline
                            # list) — scan that whole block for AZ literals.
                            indent = len(line) - len(line.lstrip())
                            for j in range(i + 1, len(lines)):
                                nxt = lines[j].split("#", 1)[0]
                                if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                                    break
                                if AWS_AZ_LITERAL.search(nxt):
                                    violate("ZONE", rel, j + 1, hardcoded)
                    elif BICEP_ZONES_LITERAL.match(code):
                        violate("ZONE", rel, i + 1,
                                "Azure zones are pinned to literal indices — leave the "
                                "resource regional or parameterize the zone")


def rule_ami(root: str) -> None:
    """aws-vm UbuntuAmi defaults to a pinned Canonical serial, never the stable/current alias."""
    for rel in aws_templates(root):
        lines = read_lines(root, rel)
        if lines is None:
            continue
        in_block = False
        for i, line in enumerate(lines):
            if line.startswith("  UbuntuAmi:"):
                in_block = True
                continue
            if in_block and re.match(r"  \S", line):
                break
            if in_block and line.strip().startswith("Default:") and "/current/" in line:
                violate("AMI", rel, i + 1,
                        "UbuntuAmi defaults to Canonical's stable/current alias — CloudFormation "
                        "re-resolves it on every update, so any update after a new Ubuntu image "
                        "replaces the instance (and rolls back); pin a release serial")


def main() -> int:
    """Run every rule against --root and report violations (exit 1 on any)."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..")))
    args = parser.parse_args()
    root = os.path.abspath(args.root)

    rule_r1a(root)
    rule_r1b(root)
    rule_r3a(root)
    rule_r3b(root)
    rule_r4(root)
    rule_email(root)
    rule_meta(root)
    rule_auth(root)
    rule_dnsrg(root)
    rule_pin(root)
    rule_zone(root)
    rule_ami(root)

    if violations:
        for v in violations:
            print(v)
        print(f"deploy-lint: {len(violations)} violation(s)", file=sys.stderr)
        return 1
    print("deploy-lint: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
