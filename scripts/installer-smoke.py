#!/usr/bin/env python3
"""Smoke test of the Compose installer on a clean host.

  scripts/installer-smoke.py ubuntu:22.04 | ubuntu:24.04 | debian:12

Boots that system with systemd in a privileged container that has no Docker, puts the release bundle
on it, and answers the installer's questions through a terminal, as an operator would: a hostname of
one's own at Cloudflare, with a token that is not real. The first run, with --print, goes through install.sh,
which unpacks the bundle; the others run the unpacked installer. Then it checks the running stack, that
a second run keeps every setting, and that the installer refuses a directory it did not create. No
certificate is issued (there is no DNS zone), so the wait for one is cut short.
"""
import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOSTNAME = "broch.example.com"
ACCESS = "access.example.com"
TOKEN = "0123456789abcdef0123456789abcdef01234567"
STACK = "/opt/broch/with-postgres"
INSTALLER = "/opt/broch-installer"
SCRIPT = ["sh", "-c", 'cat /root/from/install.sh | BROCH_INSTALLER_FROM=/root/from sh -s -- "$@"', "sh"]
DIRECT = ["python3", "-B", "-c", f"import sys; sys.path[0] = {INSTALLER!r}; import install; install.CERTIFICATE_LIMIT = 5\n"
          "try: sys.exit(install.main(sys.argv[1:]))\nexcept install.Stop as stop: sys.exit(str(stop))"]
ANSWERS = [("Number: ", "2"), ("broch.example.com: ", HOSTNAME.upper()), ("Number: ", "1"), ("on the zone): ", TOKEN),
           ("(Enter to leave Access off): ", ACCESS),
           ("issues the certificates: ", "smoke@example.com"), ("(yes/no): ", "yes")]
DOCKERFILE = """ARG SYSTEM
FROM $SYSTEM
RUN apt-get update && apt-get install -y --no-install-recommends systemd systemd-sysv python3 ca-certificates && rm -f /usr/sbin/policy-rc.d
CMD ["/sbin/init"]
"""


def docker(*args, **options):
    return subprocess.run(["docker", *args], check=True, **options)


def outside(system):
    """Boot the system, put the bundle and this file on it, and run the checks there."""
    name = f"broch-installer-smoke-{re.sub(r'[^a-z0-9]', '-', system)}"
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run([sys.executable, Path(__file__).with_name("build-installer.py"), directory], check=True)
        shutil.copy(Path(__file__).parents[1] / "docker-compose/installer/install.sh", directory)
        docker("build", "-q", "-t", name, "--build-arg", f"SYSTEM={system}", "-", input=DOCKERFILE.encode())
        subprocess.run(["docker", "rm", "-fv", name], capture_output=True)
        docker("run", "-d", "--name", name, "--privileged", "--cgroupns=private", "--tmpfs", "/run", "--tmpfs", "/tmp",
               "-v", "/var/lib/docker", "-v", "/var/lib/containerd", name)
        try:
            docker("cp", directory, f"{name}:/root/from")
            docker("cp", __file__, f"{name}:/root/installer-smoke.py")
            docker("exec", name, "python3", "/root/installer-smoke.py", "--inside")
        finally:
            subprocess.run(["docker", "rm", "-fv", name], capture_output=True)


def operator(answers, arguments=(), code=0, command=DIRECT):
    """Run the installer on a terminal, answering each question as it appears. Returns what it showed."""
    process, terminal = pty.fork()
    if process == 0:
        os.execvp(command[0], [*command, *arguments])
    shown, seen, waiting, limit = "", 0, list(answers), time.time() + 1500
    while time.time() < limit:
        if select.select([terminal], [], [], 1)[0]:
            try:
                part = os.read(terminal, 65536)
            except OSError:  # the installer ended
                part = b""
            if not part:
                break
            sys.stdout.write(part.decode("utf-8", "replace"))
            sys.stdout.flush()
            shown += part.decode("utf-8", "replace")
        if waiting and waiting[0][0] in shown[seen:]:
            seen = len(shown)
            os.write(terminal, waiting.pop(0)[1].encode() + b"\n")
    exited = os.waitstatus_to_exitcode(os.waitpid(process, 0)[1])
    check(f"the installer ends with exit code {code}", exited == code, exited)
    check("every question was asked", not waiting, waiting)
    return shown


def check(what, holds, found=""):
    print(f"{'ok  ' if holds else 'FAIL'} {what}", flush=True)
    if not holds:
        sys.exit(f"found: {found}")


def compose(*args):
    return subprocess.run(["docker", "compose", *args], cwd=STACK, check=True, capture_output=True, text=True).stdout.strip()


def inside():
    env = Path(STACK) / ".env"
    check("this system starts without Docker", subprocess.run(["which", "docker"], capture_output=True).returncode != 0)
    subprocess.run(["systemctl", "is-system-running", "--wait"], capture_output=True, timeout=120)

    plan = operator(ANSWERS[:-1], ["--print"], command=SCRIPT)
    check("install.sh checks the bundle and unpacks it", ".tar: OK" in plan and Path(INSTALLER, "install.py").is_file())
    check("--print changes nothing", "Nothing was changed" in plan and not Path("/opt/broch").exists()
          and not Path("/etc/apt/sources.list.d/docker.sources").exists())
    for step in ("https://download.docker.com/linux/", "apt-get install -y", "BROCH_MASTER_KEY=<a new random value", "docker compose up -d"):
        check(f"the plan shows `{step}`", step in plan)

    Path("/opt/broch").mkdir()
    check("a directory it did not create is refused", "did not create it" in operator([], code=1))
    Path("/opt/broch").rmdir()

    shown = operator(ANSWERS)
    settings = env.read_text()
    check(".env is readable by root only", env.stat().st_mode & 0o777 == 0o600 and env.stat().st_uid == 0)
    resolved = json.loads(compose("config", "--format", "json"))["services"]
    broch, caddy = resolved["broch"]["environment"], resolved["caddy"]["environment"]
    check("Compose reads the answers", (broch["API__WILDCARDHOSTNAME"], broch["API__ACCESSDOMAINNAME"], caddy["CLOUDFLARE_API_TOKEN"],
                                        caddy["CADDY_ACME_EMAIL"]) == (HOSTNAME, ACCESS, TOKEN, "smoke@example.com"))
    check("no secret is shown", not any(secret in shown for secret in
                                        (TOKEN, broch["BROCH_MASTER_KEY"], resolved["postgres"]["environment"]["POSTGRES_PASSWORD"])))
    running = [json.loads(line) for line in compose("ps", "--format", "json").splitlines()]
    states = {service["Service"]: service["Health"] or service["State"] for service in running}
    check("the stack runs", states == {"netns": "running", "broch": "healthy", "postgres": "healthy", "caddy": "running",
                                       "access-cert": "running"}, states)
    token = compose("exec", "-T", "broch", "cat", "/app/broch-setup-token")
    check("the setup link and token are shown", f"https://{HOSTNAME}/setup/identity" in shown and token in shown)

    again = operator([("(yes/no): ", "yes")])
    check("a second run keeps every setting", env.read_text() == settings and "stay as they are" in again)
    check("an own hostname has no label to change", "hostname of its own" in operator([], ["--change-label"], code=1))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        inside()
    elif len(sys.argv) == 2:
        outside(sys.argv[1])
    else:
        sys.exit(__doc__)
