#!/usr/bin/env python3
"""Single source of truth for the pinned broch image version across every deploy template.

The templates deliberately pin a CONCRETE stable version (not :latest) so a customer
`docker compose pull` / redeploy never silently rolls the box across an irreversible
EF-migration boundary. The cost is that the pin lives in many hand-synced sites; this
script owns them all, driven by the `scripts/BROCH_VERSION` file (kept beside this
script so the pair promotes to the public repo atomically).

  scripts/bump-broch-version.py 1.30.0   -> rewrite every pin site + BROCH_VERSION to 1.30.0, the
                                            broch-caddy image lines to that release line (1.30), and
                                            the GitHub Action's CLI integrity, read from the npm
                                            registry (so a bump needs the network, the CLI of that
                                            version must be published, and so must broch-caddy
                                            1.30.0 and 1.30)
  scripts/bump-broch-version.py --check  -> verify every site matches BROCH_VERSION (CI guard);
                                            exit 0 = in sync, 1 = drift (each drifting site listed)

SITES is the canonical catalog. Every pattern is anchored to the exact pin syntax of its file
and must match EXACTLY once -- a refactor that moves/renames a pin makes this script fail
loudly (in both modes) instead of silently skipping the site. Prose mentions of versions
(e.g. "2.1.0 or later is required" feature floors) are intentionally NOT
matched: they are historical/floor references, not pins.

CADDY_SITES pin the broch-caddy image to the release line of BROCH_VERSION (X.Y, never X.Y.Z or
:latest): publish-caddy's weekly refresh rebuilds the newest shipped line's :X.Y with security
fixes and never moves a line to another release's Caddy build, while :latest jumps to the newest
line. Each pattern matches exactly its stated count (a compose file names the image for caddy and
for access-cert).

NOT covered (different repo): the broch monorepo's marketplace createUiDefinition.json
`brochVersion` default -- bump it with the marketplace package rebuild.
"""
import http.client
import json
import os
import re
import sys
import urllib.request

REPO = os.environ.get("REPO_ROOT") or os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
VERSION_FILE = f"{REPO}/scripts/BROCH_VERSION"

SEMVER = r"\d+\.\d+\.\d+"
ACTION = "setup-broch/action.yml"

# (relative path, anchored pattern with ONE capture group around the version)
SITES = [
    # docker-compose defaults (the VM appliances embed these files verbatim, so they inherit)
    ("docker-compose/with-postgres/docker-compose.yml",
     rf"\$\{{BROCH_VERSION:-({SEMVER})\}}"),
    ("docker-compose/with-postgres-external/docker-compose.yml",
     rf"\$\{{BROCH_VERSION:-({SEMVER})\}}"),
    ("docker-compose/with-postgres-byo-cert/docker-compose.yml",
     rf"\$\{{BROCH_VERSION:-({SEMVER})\}}"),
    # .env.example documentation of the same default
    ("docker-compose/with-postgres/.env.example",
     rf"(?m)^# BROCH_VERSION=({SEMVER})$"),
    ("docker-compose/with-postgres-external/.env.example",
     rf"(?m)^# BROCH_VERSION=({SEMVER})$"),
    ("docker-compose/with-postgres-byo-cert/.env.example",
     rf"(?m)^# BROCH_VERSION=({SEMVER})$"),
    # bicep
    ("bicep/azure-vm/main.bicep",
     rf"(?m)^param brochVersion string = '({SEMVER})'$"),
    # bicep example param file: commented documentation of the default -- a stale value
    # there would DOWNGRADE (across a migration) whoever uncomments it
    ("bicep/azure-vm/main.example.bicepparam",
     rf"(?m)^// param brochVersion = '({SEMVER})'"),
    # the root README's pull example
    ("README.md",
     rf"(?m)^docker pull ghcr\.io/broch-io/broch:({SEMVER})$"),
    # cloudformation parameter default (anchored to the BrochVersion block so other
    # String parameters with semver-looking defaults can never be caught)
    ("cloudformation/aws-vm/template.yaml",
     rf"(?m)^  BrochVersion:\n    Type: String\n    Default: \"({SEMVER})\""),
    # the GitHub Action installs the Broch CLI of the same version (its tag is that version)
    (ACTION,
     rf"(?m)^        BROCH_CLI_VERSION: \"({SEMVER})\"$"),
]

LINE = r"\d+\.\d+"
CADDY_REPOSITORY = "broch-io/broch-caddy"
# A service's image line naming the release line: ONE capture group around X.Y.
CADDY_IMAGE_LINE = rf"(?m)^    image: ghcr\.io/broch-io/broch-caddy:({LINE})$"

# (relative path, anchored pattern, expected matches)
CADDY_SITES = [
    # The VM appliances embed these two files verbatim, so they inherit the pin. with-postgres-byo-cert
    # runs the stock caddy:2 image (no DNS modules needed), so it has no broch-caddy line.
    ("docker-compose/with-postgres/docker-compose.yml", CADDY_IMAGE_LINE, 2),
    ("docker-compose/with-postgres-external/docker-compose.yml", CADDY_IMAGE_LINE, 2),
]


def release_line(version: str) -> str:
    """X.Y of an X.Y.Z version: the broch-caddy tag the templates pin."""
    return ".".join(version.split(".")[:2])


# The Action checks the CLI tarball it downloads against this integrity. A bump records the npm
# registry's integrity for the new version here. --check (offline) checks only that the line is
# there and well formed; the Action itself refuses a downloaded tarball that does not match it.
SHA512_SRI = r"sha512-[A-Za-z0-9+/]{86}=="
INTEGRITY = rf"(?m)^        BROCH_CLI_INTEGRITY: \"({SHA512_SRI})\"$"
REGISTRY = "https://registry.npmjs.org/@broch/cli/"


def read_canonical() -> str:
    try:
        with open(VERSION_FILE) as f:
            version = f.read().strip()
    except FileNotFoundError:
        sys.exit(f"FAIL: {VERSION_FILE} missing — it is the single source of truth for the pin")
    if not re.fullmatch(SEMVER, version):
        sys.exit(f"FAIL: BROCH_VERSION contains {version!r}, not a plain semver (X.Y.Z)")
    return version


def scan(apply_version: str | None):
    """Walk SITES; return list of (path, found_version). apply_version rewrites in place."""
    results, errors = [], []
    for rel, pattern in SITES:
        path = f"{REPO}/{rel}"
        with open(path) as f:
            text = f.read()
        matches = list(re.finditer(pattern, text))
        if len(matches) != 1:
            errors.append(f"  {rel}: pattern matched {len(matches)}x (expected exactly 1) — pin moved/renamed?")
            continue
        m = matches[0]
        results.append((rel, m.group(1)))
        if apply_version is not None and m.group(1) != apply_version:
            start, end = m.span(1)
            with open(path, "w") as f:
                f.write(text[:start] + apply_version + text[end:])
    if errors:
        sys.exit("FAIL: pin catalog out of date with the templates:\n" + "\n".join(errors))
    return results


def scan_caddy(apply_line: str | None):
    """Walk CADDY_SITES; return a list of (path, found_line), one per image line. apply_line
    rewrites them in place. Fails loudly, writing nothing, unless every site matches its count."""
    found, errors = [], []
    for rel, pattern, count in CADDY_SITES:
        path = f"{REPO}/{rel}"
        with open(path) as f:
            text = f.read()
        matches = list(re.finditer(pattern, text))
        if len(matches) != count:
            errors.append(f"  {rel}: broch-caddy image line matched {len(matches)}x (expected exactly "
                          f"{count}, each an `image:` line naming ghcr.io/broch-io/broch-caddy:X.Y) — a line moved, "
                          "or names :latest, an X.Y.Z or no tag?")
            continue
        found.append((rel, path, text, matches))
    if errors:
        sys.exit("FAIL: broch-caddy pin catalog out of date with the templates:\n" + "\n".join(errors))
    results = []
    for rel, path, text, matches in found:
        results.extend((rel, m.group(1)) for m in matches)
        if apply_line is not None and any(m.group(1) != apply_line for m in matches):
            for m in reversed(matches):
                start, end = m.span(1)
                text = text[:start] + apply_line + text[end:]
            with open(path, "w") as f:
                f.write(text)
    return results


def require_caddy_image(tag: str) -> None:
    """Fail loudly unless ghcr.io/broch-io/broch-caddy:<tag> is published (anonymous: the image
    is public, as a customer's pull is)."""
    image = f"ghcr.io/{CADDY_REPOSITORY}:{tag}"
    try:
        with urllib.request.urlopen(
                f"https://ghcr.io/token?scope=repository:{CADDY_REPOSITORY}:pull", timeout=30) as response:
            token = json.load(response)["token"]
        request = urllib.request.Request(
            f"https://ghcr.io/v2/{CADDY_REPOSITORY}/manifests/{tag}", method="HEAD",
            headers={"Authorization": f"Bearer {token}", "Accept": ", ".join((
                "application/vnd.oci.image.index.v1+json",
                "application/vnd.docker.distribution.manifest.list.v2+json",
                "application/vnd.oci.image.manifest.v1+json",
                "application/vnd.docker.distribution.manifest.v2+json"))})
        with urllib.request.urlopen(request, timeout=30):
            pass
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
        sys.exit(f"FAIL: could not find {image} on GHCR ({error}) — the release's Caddy image is not "
                 "published yet (its publish pushes :X.Y.Z and :X.Y together), so the templates "
                 "would name a Caddy image customers cannot pull")


def require_caddy_release(version: str) -> None:
    """The release's own Caddy (:X.Y.Z, so the pin moves only once that release's Caddy shipped)
    and the line the templates pull (:X.Y)."""
    require_caddy_image(version)
    require_caddy_image(release_line(version))


def fetch_cli_integrity(version: str) -> str:
    """The npm registry's integrity for @broch/cli at `version`; fails loudly if it has none."""
    try:
        with urllib.request.urlopen(REGISTRY + version, timeout=30) as response:
            integrity = json.load(response)["dist"]["integrity"]
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
        sys.exit(f"FAIL: could not read the integrity of @broch/cli {version} from the npm registry "
                 f"({error}) — is that CLI version published?")
    if not isinstance(integrity, str) or not re.fullmatch(SHA512_SRI, integrity):
        sys.exit(f"FAIL: the npm registry gave @broch/cli {version} the integrity {integrity!r}, not a sha512")
    return integrity


def find_cli_integrity() -> tuple[str, re.Match]:
    """The Action's text and its one CLI integrity line; fails loudly unless it matches once."""
    with open(f"{REPO}/{ACTION}") as f:
        text = f.read()
    matches = list(re.finditer(INTEGRITY, text))
    if len(matches) != 1:
        sys.exit(f"FAIL: {ACTION}: the CLI integrity line matched {len(matches)}x (expected exactly 1, "
                 "a sha512 integrity) — pin moved/renamed?")
    return text, matches[0]


def pin_cli_integrity(integrity: str) -> None:
    """Rewrite the Action's CLI integrity line."""
    path = f"{REPO}/{ACTION}"
    text, match = find_cli_integrity()
    start, end = match.span(1)
    if text[start:end] != integrity:
        with open(path, "w") as f:
            f.write(text[:start] + integrity + text[end:])


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__.strip(), file=sys.stderr)
        return 2

    if sys.argv[1] == "--check":
        canonical = read_canonical()
        find_cli_integrity()  # one well-formed integrity line; the Action checks its value on each download
        line = release_line(canonical)
        drift = [(rel, v) for rel, v in scan(None) if v != canonical]
        drift += [(rel, f"broch-caddy:{v} (want broch-caddy:{line})")
                  for rel, v in scan_caddy(None) if v != line]
        if drift:
            print(f"FAIL: BROCH_VERSION is {canonical} but these sites drift:")
            for rel, v in drift:
                print(f"  {rel}: {v}")
            print("Run scripts/bump-broch-version.py <version> — never edit a pin by hand.")
            return 1
        caddy_lines = sum(count for _, _, count in CADDY_SITES)
        print(f"OK: all {len(SITES)} pin sites match BROCH_VERSION={canonical}, "
              f"and all {caddy_lines} broch-caddy image lines name its release line {line}")
        return 0

    new = sys.argv[1].lstrip("v")
    if not re.fullmatch(SEMVER, new):
        sys.exit(f"FAIL: {sys.argv[1]!r} is not a plain semver (X.Y.Z)")
    # Match every pin site, the integrity line and the Caddy image lines, read the CLI's integrity
    # and check the release's Caddy is published before rewriting anything, so a moved site, a
    # version npm does not have yet or an unpublished broch-caddy fails with every file untouched.
    scan(None)
    find_cli_integrity()
    scan_caddy(None)
    integrity = fetch_cli_integrity(new)
    line = release_line(new)
    require_caddy_release(new)
    changed = [rel for rel, v in scan(new) if v != new]
    changed += [rel for rel, v in scan_caddy(line) if v != line]
    changed = list(dict.fromkeys(changed))  # a compose file holds both pins
    pin_cli_integrity(integrity)
    with open(VERSION_FILE, "w") as f:
        f.write(new + "\n")
    print(f"BROCH_VERSION -> {new} (broch-caddy:{line}); rewrote {len(changed)} sites"
          + (":" if changed else " (all already current)"))
    for rel in changed:
        print(f"  {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
