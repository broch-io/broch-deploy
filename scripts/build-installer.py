#!/usr/bin/env python3
"""Build the Compose installer's release bundle, broch-installer-X.Y.Z.tar.

  scripts/build-installer.py [directory]     (default: dist/)

It writes the bundle and its checksum file, broch-installer-X.Y.Z.tar.sha256, and prints the install
commands. Both files go on a release of their own, with the tag installer-vX.Y.Z, where
docker-compose/installer/install.sh finds them.

The bundle holds docker-compose/installer/install.py and everything it installs from: Docker's
signing key, the with-postgres stack, the DNS fragments and the boot unit. It also records the Broch
version it installs unless told another, from scripts/BROCH_VERSION. X.Y.Z is the installer's own
version, in docker-compose/installer/VERSION. Raise it with any change to the installer or to a file
it installs. A Broch patch that only moves the image versions needs no new one; a new Broch minor or
major does.

The same commit always gives the same bytes: the files are those Git tracks, in order, with fixed
owners, modes and times, in a tar with no compression (whose output differs between zlib builds).
"""
import hashlib
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RELEASES = "https://github.com/broch-io/broch-deploy/releases/download"
SCRIPT = "https://raw.githubusercontent.com/broch-io/broch-deploy/main/docker-compose/installer/install.sh"
# What goes in, and where: the installer's own files at the top, the stack's as they are here.
SOURCES = [("docker-compose/installer/install.py", "install.py"), ("docker-compose/installer/docker.asc", "docker.asc"),
           ("docker-compose/with-postgres", "with-postgres"), ("docker-compose/caddy-tls", "caddy-tls"),
           ("docker-compose/broch-compose.service", "broch-compose.service"), ("LICENSE", "LICENSE")]


def build(directory):
    """Write the bundle and its .sha256 file; return the bundle's path and SHA-256."""
    version = (REPO / "docker-compose/installer/VERSION").read_text().strip()
    broch = (REPO / "scripts/BROCH_VERSION").read_text().strip()
    name = f"broch-installer-{version}"
    files = {"VERSION": (version + "\n").encode(), "BROCH_VERSION": (broch + "\n").encode()}
    for source, target in SOURCES:
        tracked = subprocess.run(["git", "ls-files", "-z", source], cwd=REPO, check=True, capture_output=True, text=True).stdout
        paths = [path for path in tracked.split("\0") if path]
        if not paths:
            sys.exit(f"FAIL: Git tracks nothing at {source}")
        for path in paths:
            files[target + path.removeprefix(source)] = (REPO / path).read_bytes()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for path in sorted(files):
            entry = tarfile.TarInfo(f"{name}/{path}")
            entry.size, entry.mode = len(files[path]), 0o644
            archive.addfile(entry, io.BytesIO(files[path]))
    directory.mkdir(parents=True, exist_ok=True)
    bundle = directory / f"{name}.tar"
    bundle.write_bytes(buffer.getvalue())
    digest = hashlib.sha256(buffer.getvalue()).hexdigest()
    bundle.with_name(f"{bundle.name}.sha256").write_text(f"{digest}  {bundle.name}\n")
    return bundle, digest


def main():
    bundle, digest = build(Path(sys.argv[1] if len(sys.argv) > 1 else REPO / "dist"))
    version = bundle.stem.removeprefix("broch-installer-")
    broch = (REPO / "scripts/BROCH_VERSION").read_text().strip()
    print(f"{digest}  {os.path.relpath(bundle)}\n\nInstaller {version}, installs Broch {broch} by default.\n\n"
          f"The install command, which takes the newest release:\n\ncurl -fsSL {SCRIPT} | sudo sh\n\nThis version, by hand:\n\n"
          f"curl -fsSLO {RELEASES}/installer-v{version}/{bundle.name} \\\n"
          f"  && echo '{digest}  {bundle.name}' | sha256sum -c \\\n"
          f"  && tar xf {bundle.name} \\\n"
          f"  && sudo python3 {bundle.stem}/install.py")


if __name__ == "__main__":
    main()
