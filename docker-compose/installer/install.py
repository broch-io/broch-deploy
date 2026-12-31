#!/usr/bin/env python3
"""Install Broch on one Linux host with Docker Compose (Ubuntu 22.04 or 24.04, Debian 12).

  sudo python3 install.py                   install, or start and check the install this made
  sudo python3 install.py --change-label    another label for a refused or lost name that no license activated
  sudo python3 install.py --use-own-domain  from a name under on-broch.io that no license activated, to your own DNS
  python3 install.py --print                ask, then print every command and file, and change nothing
  sudo python3 install.py --broch-version X.Y.Z   a new install of another Broch version than the default

It runs the with-postgres stack beside this file, in /opt/broch, a directory it creates and the only
one it works in. It shows every command it will run and every file it will write, and asks, before it
changes anything. It never changes the Broch version of an existing install, or its secrets.
Python standard library only.
"""
import argparse
import base64
import contextlib
import errno
import fcntl
import getpass
import http.client
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from calendar import timegm
from pathlib import Path

BUNDLE = Path(__file__).resolve().parent
ROOT = Path("/opt/broch")
STACK = ROOT / "with-postgres"
ENV = STACK / ".env"
PREVIOUS = STACK / ".env.previous"  # the old .env while a changed hostname is not settled yet
MARKER = ROOT / "installer.json"
PROJECT = STACK.name  # what Compose calls a stack in that directory

SYSTEMS = {("ubuntu", "22.04"): "jammy", ("ubuntu", "24.04"): "noble", ("debian", "12"): "bookworm"}
DOCKER_KEY = Path("/etc/apt/keyrings/docker.asc")
DOCKER_SOURCE = Path("/etc/apt/sources.list.d/docker.sources")
DOCKER_PACKAGES = ["docker-ce", "docker-ce-cli", "containerd.io", "docker-compose-plugin"]
APT = Path("/etc/apt")
COMPOSE_NEEDS = (2, 27, 2)  # the first with `docker compose config --environment`

ZONE = "on-broch.io"
# Under a two-letter country code, a name below one of these is a whole domain (example.co.uk), which Broch refuses.
COUNTRY_SECOND_LEVELS = frozenset("ac co com edu go gob gov govt ltd mil ne net nic or org plc sch".split())
AVAILABILITY = "https://api.broch.io/api/provided-names/availability?label="
# Why Broch does not give out a label. Our own words for its fixed codes: its text is never printed.
LABEL_REFUSALS = {
    "ProvidedNameLabelInvalid": "Broch does not accept that label.",
    "ProvidedNameLabelUnavailable":
        "That label is taken or reserved. If it is yours, don't install: restore the server's backup with restore.sh "
        "(with-postgres/README.md, \"Persistence\"). Without a backup, see \"The database is lost\" in that file.",
    "ProvidedNameCeilingReached":
        f"Broch gives out no more names under {ZONE} for now. Use a hostname of your own instead.",
}

# DNS provider -> its fragment in caddy-tls/, and the .env settings to ask for: (name, question, is secret).
AZURE = [("AZURE_DNS_SUBSCRIPTION_ID", "Azure subscription ID", False),
         ("AZURE_DNS_RESOURCE_GROUP", "Resource group that holds the DNS zone", False)]
PROVIDERS = [
    ("Cloudflare", "cloudflare.caddy",
     [("CLOUDFLARE_API_TOKEN", "Cloudflare API token (Zone:Read and DNS:Edit on the zone)", True)]),
    ("Route 53, with an access key", "route53.caddy",
     [("AWS_ACCESS_KEY_ID", "AWS access key ID", False), ("AWS_SECRET_ACCESS_KEY", "AWS secret access key", True)]),
    ("Route 53, with this EC2 instance's IAM role (needs a metadata hop limit of 2)", "route53-iam.caddy", []),
    ("Azure DNS, with a service principal", "azure-spn.caddy",
     [*AZURE, ("AZURE_DNS_TENANT_ID", "Tenant ID", False), ("AZURE_DNS_CLIENT_ID", "Client ID", False),
      ("AZURE_DNS_CLIENT_SECRET", "Client secret", True)]),
    ("Azure DNS, with this VM's managed identity", "azure-mi.caddy", AZURE),
]

START_LIMIT = 900         # docker compose up, which waits for Broch's /healthz
CERTIFICATE_LIMIT = 300   # the first certificate for a hostname of your own
ENROLL_LIMIT = 300        # with nothing enrolled at all
CHECK_LIMIT = 300         # after the enrollment; the server reports a failed address check from then on
CHANGE_LIMIT = 180        # Broch's answer to a changed label, and what a restarted server says of its name
POLL = 5
LAST_LOOK = 35            # the server looks every 30 s, so one more look after CHECK_LIMIT sees its report


class Stop(Exception):
    """Ends the run with a message for the operator."""


# ── Commands ─────────────────────────────────────────────────────────────────

def run(args, cwd=None, capture=False, timeout=None):
    """Run a command with none of the shell's variables, which Compose would prefer to .env's, against
    this host's own Docker engine."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": os.environ.get("HOME", "/root"),
           "LANG": "C.UTF-8", "DOCKER_CONTEXT": "default", "DEBIAN_FRONTEND": "noninteractive"}
    pipe = subprocess.PIPE if capture else None
    return subprocess.run(args, cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe)


def output(args, cwd=None):
    """A command's output, or None when it fails."""
    try:
        result = run(args, cwd, capture=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.decode("utf-8", "replace").strip() if result.returncode == 0 else None


def compose_output(*args):
    return output(["docker", "compose", *args], STACK)


def unfinished(path):
    """The file write fills before it takes path's place. A run cut short leaves it, secrets and all."""
    return path.with_name(path.name + ".new")


def write(path, content, mode):
    """Replace a file in one step. It has its mode before it has its content, and no link is followed."""
    temporary = unfinished(path)
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode), "wb") as file:
        os.fchmod(file.fileno(), mode)
        file.write(content.encode())
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


# ── What will be done: shown first, then done ────────────────────────────────

class Plan:
    def __init__(self):
        self.steps = []  # (what is shown, what does it)

    def command(self, *args, cwd=None):
        def act():
            if run(args, cwd).returncode != 0:
                raise Stop(f"This command failed: {' '.join(args)}\nFix what it says above, then run the installer again.")
        self.steps.append((f"{f'cd {cwd} && ' if cwd else ''}{' '.join(args)}", act))

    def file(self, path, content, mode=0o644, shown=None):
        shown = content if shown is None else shown
        text = "\n".join("    " + line for line in shown.strip("\n").splitlines())
        self.steps.append((f"write {path} (mode {mode:04o}):\n{text}", lambda: write(path, content, mode)))

    def show(self):
        for shown, _ in self.steps:
            print(f"\n  {shown}")

    def apply(self):
        for shown, act in self.steps:
            print(f"-> {shown.splitlines()[0]}", flush=True)
            act()


def confirm(plan, only_print, note="", undo=""):
    """Show the plan, and end here unless the operator says to run it."""
    print("\nThis is everything that will be done, as root:")
    plan.show()
    if note:
        print("\n" + note)
    if undo:
        print("\nTo undo it later:\n" + undo)
    if only_print:
        print("\nNothing was changed. Run these steps yourself, or run the installer without --print.")
        raise SystemExit(0)
    if ask("\nRun it now? (yes/no)", yes_or_no) == "no":
        raise Stop("Nothing was changed. To have the steps printed only, run it with --print.")


# ── Questions ────────────────────────────────────────────────────────────────

def ask(question, check, default=None, secret=False):
    while True:
        prompt = f"{question}{f' [{default}]' if default else ''}: "
        answer = (getpass.getpass(prompt) if secret else input(prompt)).strip() or default or ""
        try:
            return check(answer)
        except ValueError as problem:
            print(f"  {problem}")


def yes_or_no(answer):
    if answer.lower() not in ("y", "yes", "n", "no"):
        raise ValueError("Answer yes or no.")
    return "yes" if answer.lower().startswith("y") else "no"


def choose(question, options):
    print(f"\n{question}")
    for number, option in enumerate(options, 1):
        print(f"  {number}. {option}")

    def check(answer):
        if answer not in map(str, range(1, len(options) + 1)):
            raise ValueError(f"Answer a number from 1 to {len(options)}.")
        return int(answer) - 1
    return ask("Number", check)


def env_value(answer):
    """A value .env can hold in single quotes, which Compose then takes literally."""
    if not answer:
        raise ValueError("This is required.")
    if not answer.isprintable() or "'" in answer or answer.endswith("\\"):
        raise ValueError("It can't hold a single quote or a control character, or end with a backslash.")
    return answer


def is_hostname(name):
    labels = name.split(".")
    return (len(name) <= 189 and not labels[-1].isdigit()
            and all(re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels))


def is_provided(hostname):
    return f".{hostname.lower().rstrip('.')}".endswith("." + ZONE)


def own_hostname(answer):
    name = answer.lower().rstrip(".")
    if is_provided(name):
        raise ValueError(f"{ZONE} is Broch's own domain. Give a hostname in your own DNS.")
    labels = name.split(".")
    if (not is_hostname(name) or len(labels) < 3
            or len(labels) == 3 and len(labels[2]) == 2 and labels[1] in COUNTRY_SECOND_LEVELS):
        raise ValueError("Give a subdomain of your domain, such as broch.example.com.")
    return name


def access_domain(hostname):
    """The check of an Access domain beside this hostname: what Broch takes, or blank for no Access."""
    def check(answer):
        name = answer.lower().rstrip(".")
        if not answer:
            return ""
        if is_provided(name):
            raise ValueError(f"{ZONE} is Broch's own domain. Give a domain in your own DNS, or press Enter.")
        if not is_hostname(name) or "." not in name:
            raise ValueError("Give a domain such as access.example.com, or press Enter.")
        if f".{name}".endswith(f".{hostname}") or hostname.endswith(f".{name}"):
            raise ValueError(f"It must differ from {hostname} and be neither under nor above it.")
        return name
    return check


def email(answer):
    if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", answer):
        raise ValueError("Give an email address.")
    return answer


def public_address(answer):
    try:
        address = ipaddress.IPv4Address(answer)
    except ValueError:
        address = None
    if address is None or not address.is_global or address.is_multicast:
        raise ValueError("Give the public IPv4 address the internet reaches this host at: four numbers, not a private address.")
    return str(address)


def new_label(answer):
    """A label Broch will give out now."""
    label = answer.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,38}[a-z0-9]", label) or label.startswith("xn--"):
        raise ValueError("Use 3 to 40 letters, digits and hyphens, with no hyphen at either end.")
    try:
        with urllib.request.urlopen(AVAILABILITY + urllib.parse.quote(label), timeout=20) as response:
            reply = json.loads(response.read(100_000))
        available, code = reply.get("available"), reply.get("errorCode")
    except (OSError, ValueError, AttributeError, http.client.HTTPException) as problem:
        raise Stop(f"Broch did not say whether the label is free ({type(problem).__name__}), so nothing was changed. "
                   "This host needs outbound HTTPS to api.broch.io. Try again in a few minutes.") from None
    if available is True:
        return label
    refusal = LABEL_REFUSALS.get(code, "Broch does not give out that label.")
    if code == "ProvidedNameCeilingReached":
        raise Stop(refusal)
    raise ValueError(refusal)


# ── The two hostname paths: what to ask, and the .env settings the answers give ──

def ask_label():
    print(f"\nPick the label of your name. With the label \"acme\", Broch runs at share.acme.{ZONE}.\n"
          "Use your company's name. The name will be public: every certificate is listed in public logs. Once it\n"
          "is set up you can't change it.")
    while True:
        label = ask("Label", new_label)
        print(f"\n  Broch and Share:   share.{label}.{ZONE} and *.share.{label}.{ZONE}\n"
              f"  Access:            *.access.{label}.{ZONE}")
        if ask("Use these names? (yes/no)", yes_or_no) == "yes":
            return {"BROCH_WILDCARD_HOSTNAME": f"share.{label}.{ZONE}", "BROCH_ACCESS_DOMAIN": f"access.{label}.{ZONE}"}


def detect_address():
    """This host's public address as (address, where it came from), or (None, None)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("1.1.1.1", 443))  # sends nothing: it only picks the interface
            return public_address(probe.getsockname()[0]), "this host's own network address"
    except (OSError, ValueError):
        pass
    for service in ("checkip.amazonaws.com", "api.ipify.org"):
        try:
            with urllib.request.urlopen(f"https://{service}", timeout=10) as response:
                return public_address(response.read(100).decode("ascii").strip()), f"what {service} sees"
        except (OSError, ValueError, http.client.HTTPException):
            continue
    return None, None


def ask_provided(current=None):
    names = ask_label()
    address, source = detect_address()
    print("\nThis host needs a fixed public IPv4 address, with ports 80 and 443 open to the internet.")
    if address:
        print(f"Found {address}: {source}. Press Enter if that is right.")
    if current and current != address:
        print(f"The install has {current} now.")
    return {**names, "BROCH_PUBLIC_IP": ask("Public IPv4 address", public_address, address)}


def ask_own_domain():
    """The .env settings, the names of the secret ones, and the tls.caddy fragment."""
    values = {"BROCH_WILDCARD_HOSTNAME": ask("\nHostname for Broch, such as broch.example.com", own_hostname)}
    name, fragment, settings = PROVIDERS[choose(
        "Who hosts the DNS zone of that hostname? Caddy proves to Let's Encrypt that it is yours with a DNS record.",
        [provider[0] for provider in PROVIDERS])]
    for key, question, secret in settings:
        values[key] = ask(question, env_value, secret=secret)
    domain = ask("\nDomain for Access, such as access.example.com, in a DNS zone the same credential can edit\n"
                 "(Enter to leave Access off)", access_domain(values["BROCH_WILDCARD_HOSTNAME"]))
    if domain:
        values["BROCH_ACCESS_DOMAIN"] = domain
    return values, {key for key, _, secret in settings if secret}, fragment


def check_records(hostname, access=None):
    """Say which DNS records are needed, and whether they are there."""
    address, source = detect_address()
    here = address or "<the public address of this host>"
    # (the record, a name to look up for it, the address it must give)
    records = [(hostname, hostname, address), (f"*.{hostname}", f"broch-installer-check.{hostname}", address)]
    if access:  # each developer's own machine, where the broch CLI listens
        records.append((f"*.{access}", f"broch-installer-check.{access}", "127.200.0.1"))
    print("\nBroch needs these DNS records (DNS only, not proxied):")
    for record, _, wanted in records:
        print(f"  A  {record}    {wanted or here}")
    found = []
    for _, name, _ in records:
        try:
            found.append({entry[4][0] for entry in socket.getaddrinfo(name, 443, socket.AF_INET, socket.SOCK_STREAM)})
        except (OSError, UnicodeError):
            found.append(set())
    if all(wanted in addresses for (_, _, wanted), addresses in zip(records, found)):
        print(f"All are there. This host's public address is {address} ({source}).")
        return
    print("WARNING: not all are there, as seen from this host:")
    for (record, _, _), addresses in zip(records, found):
        print(f"  {record}: {', '.join(sorted(addresses)) or 'no address'}")
    print(f"This host's public address is {f'{address} ({source})' if address else 'not known'}. Create or correct them.\n"
          f"{hostname} and *.{hostname} can point elsewhere if a load balancer there stands in front of this host.\n"
          "You can go on now and do it afterwards.")


# ── .env ─────────────────────────────────────────────────────────────────────

def set_env(text, values):
    """.env text with these settings, in place of the lines that set them (or that show them, commented)."""
    for key, value in values.items():
        line = f"{key}='{value}'" if value else f"{key}="
        text, count = re.subn(rf"(?m)^[ \t]*(?:export[ \t]+)?{key}[ \t]*=.*$", lambda _: line, text)
        if not count:
            text, count = re.subn(rf"(?m)^# {key}=.*$", lambda _: line, text, count=1)
        if not count:
            text = f"{text.rstrip()}\n{line}\n"
    return text


def shown_env(values, generated=(), secret=()):
    """The lines a plan shows: never a secret."""
    def shown(key, value):
        if key in generated:
            return f"<a new random value: openssl {generated[key]}>"
        return "<the value you entered>" if key in secret else f"'{value}'" if value else ""
    return "\n".join(f"{key}={shown(key, value)}" for key, value in values.items())


def read_env():
    """The install's settings, as Compose reads them."""
    text = compose_output("config", "--environment")
    if text is None:
        raise Stop(f"Docker Compose can't read {ENV}. To see why (it can show a secret of that file):\n"
                   f"  cd {STACK} && sudo docker compose config --quiet")
    settings = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if len(settings.get("BROCH_MASTER_KEY", "").encode()) < 32:
        raise Stop(f"BROCH_MASTER_KEY in {ENV} is shorter than 32 bytes. Put back the key this install was made with.")
    return settings


# ── The running server ───────────────────────────────────────────────────────

def container_file(path):
    """A file of Broch's container, running or stopped, or None."""
    container = compose_output("ps", "-aq", "broch")
    if not container:
        return None
    try:
        result = run(["docker", "cp", f"{container.splitlines()[0]}:{path}", "-"], capture=True, timeout=60)
        if result.returncode != 0:
            return None
        with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
            return archive.extractfile(archive.next()).read(100_000).decode()
    except (OSError, subprocess.TimeoutExpired, tarfile.TarError, AttributeError, ValueError):
        return None


def read_state(hostname):
    """What the server says about its name, or None: no file, half a file and a file for another name all
    mean that nothing is known."""
    try:
        state = json.loads(container_file("/app/broch-provided-name.json") or "")
    except ValueError:
        return None
    return state if isinstance(state, dict) and state.get("hostname") == hostname else None


def enrollment(state):
    found = (state or {}).get("enrollment")
    return found if isinstance(found, dict) else {}


def plain(text):
    """Text from the server or a tool, safe to print, with the names .env uses for its settings."""
    text = "".join(c if c.isprintable() or c == "\n" else " " for c in str(text))[:3000].strip()
    for server, ours in (("API__WILDCARDHOSTNAME", "BROCH_WILDCARD_HOSTNAME"), ("API__ACCESSDOMAINNAME", "BROCH_ACCESS_DOMAIN"),
                         ("API__PUBLICIP", "BROCH_PUBLIC_IP"), ("API__PROVIDEDNAMERETRYSECRET", "BROCH_PROVIDED_NAME_RETRY_SECRET"),
                         ("API__PROVIDEDNAMERECOVERYCODE", "BROCH_PROVIDED_NAME_RECOVERY_CODE"),
                         ("API__PROVIDEDNAMERECOVERYLICENSEKEY", "BROCH_PROVIDED_NAME_RECOVERY_LICENSE_KEY")):
        text = text.replace(server, ours)
    return text


def standing(state):
    """How the name stands: (outcome, the server's words), the outcome None while nothing is settled."""
    if state is None:
        return None, ""
    if state.get("startupRefusal"):
        return "refused", plain(state["startupRefusal"])
    now = enrollment(state)
    name_state, refusal = now.get("state"), plain(now.get("refusal") or "")
    if name_state in ("Held", "Suspended", "Removed"):
        return "lost", refusal or f"The name is {name_state}."
    if now.get("failedCheck"):
        return "unreachable", plain(now["failedCheck"])
    if name_state in ("Reserved", "Active", "Retention"):
        return "ready", refusal
    return ("refused", refusal) if refusal else (None, "")


def await_name(hostname):
    """Wait until the address is verified or the server reports why not. Gives up after a while: the
    server goes on trying."""
    print(f"\nWaiting for {hostname}: Broch checks that this host answers for it (about 10 minutes at most).", flush=True)
    began, last_look = time.time(), False
    while True:
        state = read_state(hostname)
        outcome, words = standing(state)
        if outcome or last_look:
            return outcome, words
        enrolled = str(enrollment(state).get("enrolledAt") or "")[:19]
        try:
            limit = timegm(time.strptime(enrolled, "%Y-%m-%dT%H:%M:%S")) + CHECK_LIMIT
        except ValueError:
            limit = began + ENROLL_LIMIT
        last_look = time.time() >= limit
        time.sleep(LAST_LOOK if last_look else POLL)


def https_answers(hostname):
    """Whether Broch answers for the hostname on this host, with a certificate this host trusts."""
    try:
        with socket.create_connection(("127.0.0.1", 443), timeout=10) as plain_socket:
            with ssl.create_default_context().wrap_socket(plain_socket, server_hostname=hostname) as secure:
                secure.sendall(f"GET /healthz HTTP/1.1\r\nHost: {hostname}\r\nConnection: close\r\n\r\n".encode())
                return secure.recv(64).split(b"\r\n")[0].split(b" ")[1:2] == [b"200"]
    except OSError:
        return False


def await_certificate(hostname):
    print(f"\nWaiting for the certificate of {hostname} ({CERTIFICATE_LIMIT // 60} minutes at most).", flush=True)
    limit = time.time() + CERTIFICATE_LIMIT
    while not https_answers(hostname):
        if time.time() >= limit:
            return False
        time.sleep(POLL)
    return True


def server_log():
    return plain((compose_output("logs", "--no-color", "--tail", "15", "broch") or "")[-3000:])


def start():
    """docker compose up, which returns once Broch answers /healthz, or can't."""
    print(f"-> cd {STACK} && docker compose up -d", flush=True)
    try:
        return run(["docker", "compose", "up", "-d"], STACK, timeout=START_LIMIT).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def rerun(options=""):
    """The command that runs this file again, wherever the bundle was unpacked."""
    return f"sudo python3 {BUNDLE / 'install.py'}{options}"


def report(settings, started):
    """Say how the install stands and how to set up sign-in. Returns the exit code."""
    hostname = settings["BROCH_WILDCARD_HOSTNAME"]
    provided = is_provided(hostname)
    good = started
    if provided:
        outcome, words = await_name(hostname) if started else standing(read_state(hostname))
        now = enrollment(read_state(hostname))
        name_state, activated = now.get("state"), now.get("everActivated") is True
        good = started and (outcome is None or outcome == "ready" and not words)
        if outcome == "refused":
            print(f"\nBroch did not set up {hostname}. The server says:\n  {words}\n"
                  f"If the label is the reason and no license was ever activated for this name: {rerun(' --change-label')}\n"
                  f"If one was, keep the label: see \"The database is lost\" in {STACK}/README.md.")
        elif outcome == "unreachable":
            # Broch goes on trying a first address for an hour, then the name is lost. A name that was verified before stays at its old one.
            first = name_state == "Pending" and not activated
            print(f"\n{hostname} is not reachable yet. The server says:\n  {words}\n"
                  f"If the address is wrong, correct BROCH_PUBLIC_IP in {ENV}, then: cd {STACK} && sudo docker compose up -d\n"
                  "If a firewall is in the way, open port 443. " + (
                      "Nothing more is needed, but the name is lost if Broch can't reach this host within an hour of the setup." if first else
                      f"If Broch has stopped trying, then also: cd {STACK} && sudo docker compose restart broch"))
        elif outcome == "lost":
            print(f"\nThis server no longer has {hostname}. The server says:\n  {words}")
            if name_state != "Suspended" and not activated:
                print("If no license was ever activated for it, take another name with one of these:\n"
                      f"  {rerun(' --change-label')}\n  {rerun(' --use-own-domain')}")
        elif started and words:
            print(f"\n{hostname} is set up, but the server reports a problem:\n  {words}")
        elif started:
            print(f"\n{hostname} is set up." if outcome else f"\n{hostname} is not confirmed yet, and the server goes on trying.")
        if started and outcome in (None, "ready") and not activated:
            print("Unless you just did, activate a license within 7 days of setting up the name (Configuration, then License), or it is given up.")
    elif started:
        if await_certificate(hostname):
            print(f"\nBroch has its certificate and answers for https://{hostname} on this host. Others reach it once its DNS records point here.")
        else:
            print(f"\nThere is no certificate for {hostname} yet. Caddy goes on trying. To see why:\n"
                  f"  cd {STACK} && sudo docker compose logs caddy")
    if not started:
        print("\nBroch did not start. The end of its log:\n" + server_log() + "\n\nFix the cause, then run the installer again. It keeps the settings and the data:\n  " + rerun())
    token = container_file("/app/broch-setup-token")
    if token and re.fullmatch(r"[\x21-\x7e]{16,200}", token.strip()):
        print(f"\nSet up sign-in:\n  https://{hostname}/setup/identity\n  Setup token: {token.strip()}\n"
              "The token works for 60 minutes. To read the next one:\n"
              f"  cd {STACK} && sudo docker compose exec broch cat /app/broch-setup-token")
    elif settings.get("BROCH_SETUP_TOKEN"):
        print(f"\nIf sign-in is not set up yet: https://{hostname}/setup/identity, with BROCH_SETUP_TOKEN from {ENV}.")
    elif started:
        print(f"\nNo setup token is waiting. If sign-in is set up, open https://{hostname}\nIf not, read the next token with:\n"
              f"  cd {STACK} && sudo docker compose exec broch cat /app/broch-setup-token\nand enter it at https://{hostname}/setup/identity")
    if not provided and not settings.get("BROCH_ACCESS_DOMAIN"):
        print(f"\nAccess is off until you set BROCH_ACCESS_DOMAIN in {ENV} ({STACK}/README.md says how).")
    print(f"\nEverything is in {STACK}; its README.md covers backups, upgrades and a boot unit. Keep a copy of .env:\n"
          "without its BROCH_MASTER_KEY a backup of the database can't be read.")
    return 0 if good else 1


# ── Checks before anything changes ───────────────────────────────────────────

def system():
    """(ID, codename) of this Linux, when it is one the installer supports."""
    try:
        text = Path("/etc/os-release").read_text()
    except OSError:
        text = ""
    release = dict(line.split("=", 1) for line in text.replace('"', "").splitlines() if "=" in line)
    found = (release.get("ID"), release.get("VERSION_ID"))
    if found not in SYSTEMS:
        raise Stop("This installer supports Ubuntu 22.04 and 24.04 and Debian 12. On another Linux, follow with-postgres/README.md.")
    return found[0], SYSTEMS[found]


def check_ports():
    """Nothing else may use the ports Caddy needs."""
    if output(["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={PROJECT}", "--filter",
               "label=com.docker.compose.service=netns"]):
        return  # this install's own stack holds them
    taken = []
    for port, kind, name in ((80, socket.SOCK_STREAM, "80"), (443, socket.SOCK_STREAM, "443"), (443, socket.SOCK_DGRAM, "443/udp")):
        for family, anywhere in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
            try:
                with socket.socket(family, kind) as probe:
                    if family == socket.AF_INET6:
                        probe.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    if kind == socket.SOCK_STREAM:  # a closed connection still winding down is no conflict
                        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind((anywhere, port))
            except OSError as problem:
                if problem.errno == errno.EADDRINUSE and name not in taken:  # no IPv6 or no root says nothing
                    taken.append(name)
    if taken:
        raise Stop(f"Something else on this host uses port {' and '.join(taken)}, which Broch needs. See what it is with\n"
                   "  sudo ss -tulpn\nand stop it, then run the installer again. Nothing was changed.")


def check_docker():
    """Docker as it is on this host: False when it is missing, and a Stop when it can't be used."""
    found = shutil.which("docker")
    if not found:
        return False
    if found.startswith("/snap/"):
        raise Stop(f"Docker on this host is the Ubuntu snap, which can't read files in {ROOT.parent}. If nothing else needs it, remove it\n"
                   "(sudo snap remove docker) and run this again: the installer then installs Docker from Docker's repository.")
    engine = output(["docker", "version", "--format", "{{.Server.Version}}"])
    if engine is None:
        if os.geteuid() != 0:
            print("Without root, the installer can't look at Docker on this host.")
            return True
        raise Stop("Docker is installed, but its engine does not answer. Start it (sudo systemctl start docker), then run this again.\n"
                   "If this installer was cut short while it installed Docker, finish that first:\n"
                   f"  sudo dpkg --configure -a && sudo apt-get install --no-remove {' '.join(DOCKER_PACKAGES)}")
    compose = output(["docker", "compose", "version", "--short"])
    if compose is None or tuple(map(int, re.findall(r"\d+", compose)[:3])) < COMPOSE_NEEDS:
        raise Stop(f"Broch needs Docker Compose {'.'.join(map(str, COMPOSE_NEEDS))} or later, and this host has {plain(compose or 'none')}. Install or upgrade it\n"
                   "(docker-compose-plugin from Docker's repository, docker-compose-v2 from Ubuntu's), then run this again:\n"
                   "  https://docs.docker.com/compose/install/linux/")
    if int(re.match(r"\d*", engine).group() or 0) < 29:
        print(f"WARNING: this is Docker Engine {plain(engine)}. Before version 29, a reboot can leave Broch stopped: upgrade Docker, or\n"
              "install the boot unit with-postgres/README.md describes under \"Lifecycle\".")
    return True


def check_no_other_stack():
    label = f"label=com.docker.compose.project={PROJECT}"
    if output(["docker", "ps", "-aq", "--filter", label]) or output(["docker", "volume", "ls", "-q", "--filter", label]):
        raise Stop(f"Docker already has containers or volumes of a stack named {PROJECT} that this installer did not make.\n"
                   "If it is your Broch, upgrade it by hand: its README.md, \"Upgrading\". If it is left over from an install you\n"
                   f"removed, delete it, and its database with it: sudo docker compose -p {PROJECT} down -v")


def is_installed():
    """Whether this installer's own install is here. Anything else in its place is left alone."""
    for path in (ROOT, STACK, MARKER, ENV, PREVIOUS):
        if path.is_symlink():
            raise Stop(f"{path} is a link. The installer works only on files it created.")
    if ROOT.exists() and not MARKER.is_file():
        raise Stop(f"{ROOT} exists, and this installer did not create it. To upgrade a Broch you installed by hand, follow\n"
                   "\"Upgrading\" in its README.md. Otherwise move the directory away.")
    if ENV.exists() and os.geteuid() != 0:
        raise Stop(f"Run it with sudo: only root can read {ENV}.")
    return ENV.exists()


# ── What it does ─────────────────────────────────────────────────────────────

def has_docker_source():
    """Whether apt already uses Docker's repository."""
    for path in (APT / "sources.list", *APT.glob("sources.list.d/*.list"), *APT.glob("sources.list.d/*.sources")):
        for entry in re.split(r"\n\s*\n", path.read_text(errors="replace").lower()) if path.is_file() else ():
            lines = [line.strip() for line in entry.splitlines() if not line.strip().startswith("#")]
            if any("download.docker.com" in line for line in lines) and not any(re.fullmatch(r"enabled:\s*(no|false|off|0)", line) for line in lines):
                return True
    return False


def add_docker(plan, name, codename, add_source):
    if add_source:
        architecture = output(["dpkg", "--print-architecture"])
        plan.command("install", "-m", "0755", "-d", str(DOCKER_KEY.parent))
        plan.command("install", "-m", "0644", str(BUNDLE / DOCKER_KEY.name), str(DOCKER_KEY))
        plan.file(DOCKER_SOURCE, f"Types: deb\nURIs: https://download.docker.com/linux/{name}\nSuites: {codename}\n"
                                 f"Components: stable\nArchitectures: {architecture}\nSigned-By: {DOCKER_KEY}\n")
    plan.command("apt-get", "update")
    # It fails rather than remove a package that conflicts, such as another containerd.
    plan.command("apt-get", "install", "-y", "--no-remove", "-o", "DPkg::Lock::Timeout=300", *DOCKER_PACKAGES)
    plan.command("systemctl", "enable", "--now", "docker")


def install(version, name, codename, has_docker, only_print):
    if has_docker:
        check_no_other_stack()
    check_ports()
    own = choose("Which hostname should Broch have?", [
        f"A name under {ZONE}, which Broch provides. You need no DNS provider.",
        "A hostname in your own DNS, at Cloudflare, Route 53 or Azure DNS."])
    fragment, secret = None, set()
    if own:
        values, secret, fragment = ask_own_domain()
        check_records(values["BROCH_WILDCARD_HOSTNAME"], values.get("BROCH_ACCESS_DOMAIN"))
    else:
        values = ask_provided()
    values["CADDY_ACME_EMAIL"] = ask("\nEmail for Let's Encrypt, which issues the certificates", email)
    generated = {"BROCH_MASTER_KEY": "rand -base64 48", "POSTGRES_PASSWORD": "rand -hex 32"}
    values = {"BROCH_VERSION": version, **values, "BROCH_MASTER_KEY": base64.b64encode(secrets.token_bytes(48)).decode(),
              "POSTGRES_PASSWORD": secrets.token_hex(32)}
    if not own:
        generated["BROCH_PROVIDED_NAME_RETRY_SECRET"] = "rand -hex 32"
        values["BROCH_PROVIDED_NAME_RETRY_SECRET"] = secrets.token_hex(32)

    plan = Plan()
    add_source = not has_docker and not has_docker_source()
    if not has_docker:
        add_docker(plan, name, codename, add_source)
    plan.steps.append((f"check that Docker has no other stack named {PROJECT}", check_no_other_stack))
    plan.command("install", "-m", "0755", "-d", str(ROOT))
    plan.file(MARKER, json.dumps({"createdBy": "broch-installer", "version": version}) + "\n")
    parts = ("with-postgres", "caddy-tls", "broch-compose.service")
    if unfinished(ENV).exists():  # before the chmod below, which would let every user read it
        plan.command("rm", str(unfinished(ENV)))
    plan.command("cp", "-r", *(str(BUNDLE / part) for part in parts), str(ROOT))
    plan.command("chmod", "-R", "u=rwX,go=rX", *(str(ROOT / part) for part in parts))  # the bundle may be unpacked for one user only
    if fragment:
        plan.command("cp", str(BUNDLE / "caddy-tls" / fragment), str(STACK / "tls.caddy"))
    plan.file(ENV, set_env((BUNDLE / "with-postgres/.env.example").read_text(), values), 0o600,
              "# with-postgres/.env.example, with these lines set:\n" + shown_env(values, generated, secret))
    plan.command("docker", "compose", "pull", cwd=STACK)
    undo = (f"  cd {STACK} && sudo docker compose down -v    (this deletes Broch's database)\n  sudo rm -r {ROOT}")
    if not has_docker:
        undo += f"\n  sudo apt-get purge {' '.join(DOCKER_PACKAGES)}"
    if add_source:
        undo += f"\n  sudo rm -f {DOCKER_SOURCE} {DOCKER_KEY}"
    if not own:  # above the commands: they remove what the backup saves
        undo = ("This doesn't free the name: its label stays refused for months.\n"
                f"If you may want it back, first run sudo sh backup.sh in\n{STACK}, and move its two files out of {ROOT}.\n{undo}")
    confirm(plan, only_print, f"  then: cd {STACK} && docker compose up -d", undo)
    plan.apply()
    return report(values, start())


def resume(only_print):
    """The install is here: finish it, or start it again, with the settings it has."""
    settings = read_env()
    print(f"Broch {plain(settings.get('BROCH_VERSION') or '')} is installed in {ROOT}. Its settings and version stay as they are.\n"
          f"To upgrade, follow \"Upgrading\" in {STACK}/README.md.")
    check_ports()
    plan = Plan()
    if PREVIOUS.exists():  # the same as .env: a change of the hostname was cut short before it changed anything
        plan.steps.append((f"rm {PREVIOUS}", PREVIOUS.unlink))
    confirm(plan, only_print, f"  cd {STACK} && docker compose up -d")
    plan.apply()
    return report(settings, start())


def never_activated(hostname):
    """Refuse unless the server itself says that no license ever activated its name."""
    if not is_provided(hostname):
        raise Stop(f"This install has a hostname of its own, {hostname}. The installer changes only a name under {ZONE}.")
    activated = enrollment(read_state(hostname)).get("everActivated")
    if activated is True:
        raise Stop(f"A license has activated {hostname}, so the installer can't change it. To move to your own domain, restore a\n"
                   f"backup on a new server there ({STACK}/README.md, \"Persistence\").")
    if activated is not False:
        raise Stop(f"The server has not said yet whether a license ever activated {hostname}, so its hostname was not changed. Start it, then try again:\n"
                   f"  {rerun()}")


def check_restarted(hostname):
    """never_activated by what a new container says. A running server's file can be an hour behind a license
    activation; a new container has none until the server writes one from its database."""
    limit = time.time() + CHANGE_LIMIT
    while enrollment(read_state(hostname)).get("everActivated") is None and time.time() < limit:
        time.sleep(POLL)
    never_activated(hostname)


def how_it_ends(hostname):
    """What settle does, for a plan."""
    stop = "  docker compose stop broch\n" if is_provided(hostname) else ""
    return (f"  then: cd {STACK} && docker compose up -d\n\n"
            f"If Broch takes {hostname}, the change stays, and the installer can't undo it:\n  rm {PREVIOUS}\n"
            f"If not, the old settings go back:\n{stop}  mv {PREVIOUS} {ENV}\n  docker compose up -d")


def change(settings, values, only_print, fragment=None, secret=()):
    """Give the install another hostname, and put the old one back if the server can't take it."""
    old_hostname, old_text = settings["BROCH_WILDCARD_HOSTNAME"], ENV.read_text()
    plan = Plan()
    if fragment:  # with another label, the server itself refuses once a license has activated the name
        plan.command("docker", "compose", "up", "-d", "--force-recreate", "broch", cwd=STACK)
        plan.steps.append((f"check that no license has activated {old_hostname}: \"everActivated\" must be false in what this shows\n"
                           "    docker compose exec broch cat /app/broch-provided-name.json", lambda: check_restarted(old_hostname)))
    plan.file(PREVIOUS, old_text, 0o600, f"# a copy of {ENV}, to go back to; deleted at the end")
    if fragment:
        plan.command("cp", str(BUNDLE / "caddy-tls" / fragment), str(STACK / "tls.caddy"))
    plan.file(ENV, set_env(old_text, values), 0o600, "# as it is, with these lines set:\n" + shown_env(values, secret=secret))
    confirm(plan, only_print, how_it_ends(values["BROCH_WILDCARD_HOSTNAME"]))
    plan.apply()
    return settle(values["BROCH_WILDCARD_HOSTNAME"])


def settle(hostname):
    """Start Broch with the changed .env. Keep it when the server takes the new hostname, or put the old one
    back. Says which, and reports on the install. Returns the exit code."""
    started, stopped = start(), False
    if is_provided(hostname):
        print(f"\nWaiting for Broch's answer about {hostname} ({CHANGE_LIMIT // 60} minutes at most).", flush=True)
        limit = time.time() + CHANGE_LIMIT
        while True:
            state = read_state(hostname)
            taken, reason = bool(enrollment(state).get("state")), standing(state)[1]
            if taken or reason or not started or time.time() >= limit:
                break
            time.sleep(POLL)
        if not taken:
            # Stopped before the last look, so that the server's answer can't change after it.
            if run(["docker", "compose", "stop", "broch"], STACK).returncode != 0:
                raise Stop(f"Docker could not stop Broch, so it is not known whether {hostname} was taken. Run the installer again: it goes on here.")
            stopped, taken = True, bool(enrollment(read_state(hostname)).get("state"))
        reason = reason or ("Broch's licensing service did not answer in time." if started else server_log())
    else:
        found = output(["docker", "inspect", (compose_output("ps", "-aq", "broch") or "none").splitlines()[0]])
        container = json.loads(found or "[{}]")[0]
        taken = (f"API__WILDCARDHOSTNAME={hostname}" in container.get("Config", {}).get("Env", [])
                 and container.get("State", {}).get("Health", {}).get("Status") == "healthy")
        reason = server_log()
    if taken:
        PREVIOUS.unlink()
    else:
        os.replace(PREVIOUS, ENV)
    if stopped or not taken:
        started = start()
    settings = read_env()
    if taken:
        print(f"\nThe hostname is now {hostname}. If sign-in was set up, update the redirect URI at your identity provider.")
    else:
        print(f"\nThe hostname was not changed; {settings['BROCH_WILDCARD_HOSTNAME']} is back. The reason:\n{reason}")
    code = report(settings, started)
    return code if taken else 1


@contextlib.contextmanager
def only_run():
    """Hold a lock on /opt, so that two runs never work at once."""
    directory = os.open(ROOT.parent, os.O_RDONLY)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("Another run of the installer has not ended. Let it end, then run this again.") from None
        yield
    finally:
        os.close(directory)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--print", action="store_true", dest="only_print", help="print the steps and change nothing")
    parser.add_argument("--broch-version", type=exact_version, metavar="X.Y.Z",
                        help="the Broch version of a new install, in place of the one this installer was tested with")
    changes = parser.add_mutually_exclusive_group()
    changes.add_argument("--change-label", action="store_true", help=f"replace a refused or lost name under {ZONE} that no license activated")
    changes.add_argument("--use-own-domain", action="store_true", help=f"move to your own DNS from a name under {ZONE} that no license activated")
    options = parser.parse_args(arguments)
    try:
        version = (BUNDLE / "BROCH_VERSION").read_text().strip()
    except OSError:
        raise Stop("Run the installer from the release bundle (broch-installer-X.Y.Z.tar): its files are missing here.") from None
    os.umask(0o022)
    name, codename = system()
    if os.geteuid() != 0 and not options.only_print:
        raise Stop(f"Run it with sudo: {rerun()}\nTo see what it does first, without root: python3 {BUNDLE / 'install.py'} --print")
    with only_run():
        return operate(options, version, name, codename)


def exact_version(value):
    """A release version. backup.sh and restore.sh refuse a moving tag such as latest and a suffix such as
    -rc.1. (They also take a candidate build, sha-<commit>.)"""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise argparse.ArgumentTypeError(f"give a release version such as 1.2.3, not {value!r}")
    return value


def operate(options, version, name, codename):
    installed, has_docker = is_installed(), check_docker()
    if not installed:
        if options.change_label or options.use_own_domain:
            raise Stop(f"There is no install in {ROOT} to change. To install Broch: {rerun()}")
        if options.broch_version and options.broch_version != version:
            print(f"Installing Broch {options.broch_version}. This installer was tested with {version}.")
        return install(options.broch_version or version, name, codename, has_docker, options.only_print)
    if not has_docker:
        raise Stop(f"Broch is installed in {ROOT}, but Docker is gone. Install Docker again, then run this again.")
    if options.broch_version:
        print("--broch-version is for a new install only: this one keeps its Broch version.")
    if PREVIOUS.exists() and PREVIOUS.read_bytes() != ENV.read_bytes():
        hostname = read_env()["BROCH_WILDCARD_HOSTNAME"]
        confirm(Plan(), options.only_print, f"An earlier change of the hostname to {hostname} was cut short. This finishes it; run the installer again for\n"
                f"anything else.\n\n{how_it_ends(hostname)}")
        return settle(hostname)
    settings = read_env()
    hostname = settings["BROCH_WILDCARD_HOSTNAME"]
    if options.change_label:
        never_activated(hostname)
        values = ask_provided(settings.get("BROCH_PUBLIC_IP"))
        if not settings.get("BROCH_ACCESS_DOMAIN"):
            values["BROCH_ACCESS_DOMAIN"] = ""
        return change(settings, values, options.only_print)
    if options.use_own_domain:
        never_activated(hostname)
        values, secret, fragment = ask_own_domain()
        check_records(values["BROCH_WILDCARD_HOSTNAME"], values.get("BROCH_ACCESS_DOMAIN"))
        # Broch refuses to start with an Access domain under on-broch.io here, and the retry secret has no use.
        values = {"BROCH_ACCESS_DOMAIN": "", **values, "BROCH_PROVIDED_NAME_RETRY_SECRET": ""}
        return change(settings, values, options.only_print, fragment, secret)
    return resume(options.only_print)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stop as stop:
        sys.exit(f"\n{stop}")
    except (KeyboardInterrupt, EOFError):
        sys.exit(f"\nStopped. To go on, run the installer again. It keeps what is already there:\n  {rerun()}")
