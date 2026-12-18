#!/usr/bin/env python3
"""Reboot test: a Compose stack comes back after a Docker daemon restart, with nobody touching it.

Caddy and broch share one network namespace, owned by the do-nothing `netns` service (see the
compose files). A restart policy brings each container back after a reboot, but a container that
joins another's namespace starts only if that container is running, and a site whose namespace
belongs to a container that restarted stays down until the stack is recreated. So this runs the
stack as a customer would and restarts the Docker daemon under it, and fails unless the site
answers through Caddy afterwards with no `docker compose` command run in between.

How. The stack runs in a Docker-in-Docker container (`--privileged`), so restarting that container
restarts the daemon the stack runs on, like a host reboot. `/var/run` is a tmpfs there, so each
restart starts with the empty runtime state (pid files, containerd and namespace state) a reboot
leaves. Odd-numbered restarts stop the daemon cleanly (a reboot); even-numbered ones kill it (a
crash). Docker Engine 29 waits up to 5 s for a container's network-mode owner when it restores
containers; earlier engines do not wait, and a failed start is never retried, which is why the
Compose templates require Engine 29 or later. The images
the outer test already pulled are copied in (no second pull). The managed-TLS variants have no DNS
zone in CI, so their tls.caddy is swapped for `tls internal` (Caddy's own CA): the probe needs a
certificate, and ACME issuance is not what this tests. Everything else is the customer's template.

The Docker Engine under test is the one DIND_IMAGE pins; set REBOOT_TEST_DIND_IMAGE to try another
(for example docker:28.5.2-dind).

Usage, from a variant directory whose .env is filled in (as the boot test's earlier steps leave it):
  python3 ../../scripts/compose-reboot-test.py <variant> [restarts, default 2]
Exit 0 = every restart recovered; 1 = the site did not answer, or the test could not run.
"""
import os
import shlex
import subprocess
import sys
import time

DIND_IMAGE = os.environ.get("REBOOT_TEST_DIND_IMAGE") or \
    "docker:29.9.2-dind@sha256:9e79b879b177fbd72c34376a3dd3d91747da5db49e1f560f76aea59561471977"
DIND = "broch-reboot-test"
EXTERNAL_PG_IMAGE = "postgres:17-alpine"
STACK = "/stack"


class Failed(Exception):
    """The test failed: the message is the CI error."""


def run(*args, check=True, quiet=False, timeout=120, **kwargs):
    """A command; a nonzero exit (with check) or a timeout fails the test."""
    try:
        result = subprocess.run(list(args), capture_output=True, text=True, errors="replace", timeout=timeout,
                                **kwargs)
    except subprocess.TimeoutExpired:
        if check:
            raise Failed(f"{' '.join(args[:8])} did not finish within {timeout} s")
        return subprocess.CompletedProcess(args, 124, "", "timed out")
    if check and result.returncode:
        raise Failed(f"{' '.join(args[:8])} failed ({result.returncode}): {result.stderr.strip()[-800:]}")
    if not quiet and result.stdout.strip():
        print(result.stdout.strip(), flush=True)
    return result


def inner(*args, check=True, quiet=False, timeout=120):
    return run("docker", "exec", DIND, *args, check=check, quiet=quiet, timeout=timeout)


def env_file(path):
    values = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            name, sep, value = line.strip().partition("=")
            if sep and not name.startswith("#"):
                values[name.strip()] = value.strip().strip("'\"")
    return values


def wait_daemon(seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if inner("docker", "info", check=False, quiet=True, timeout=15).returncode == 0:
            return True
        time.sleep(2)
    return False


def answers(host):
    """True when /healthz answers 200 through Caddy on the published 443: broch, not just Caddy, is up.

    Asked from the Docker-in-Docker container itself, the stack's host, so no port leaves it. That
    image has no curl, and busybox wget cannot send the site's name as SNI, so openssl s_client does.
    """
    request = shlex.quote(f"GET /healthz HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n")
    probe = (f"printf %s {request} | timeout 10 openssl s_client -connect 127.0.0.1:443 "
             f"-servername {shlex.quote(host)} -quiet 2>/dev/null | head -n 1")
    status = inner("sh", "-c", probe, check=False, quiet=True, timeout=20).stdout.split()
    return status[1:2] == ["200"]


def wait_answers(host, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if answers(host):
            return True
        time.sleep(3)
    return False


def states(project):
    return inner("docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
                 "--format", "{{.Names}}: {{.Status}}", check=False, quiet=True, timeout=30).stdout.strip()


def diagnostics(project):
    """What the inner stack and daemon looked like when the test failed (the container is removed next)."""
    print("::group::reboot test: inner stack, daemon log and compose logs", flush=True)
    print(states(project), flush=True)
    # A container the daemon failed to start on restore has no logs of its own: its error is here.
    # pg-external (the external variant's database stand-in) carries no compose label.
    print(inner("sh", "-c", f"docker inspect -f '{{{{.Name}}}} {{{{.State.Status}}}} {{{{.State.Error}}}}' "
                f"$(docker ps -aq --filter label=com.docker.compose.project={project}) "
                "$(docker ps -aq --filter name=^pg-external$)",
                check=False, quiet=True, timeout=30).stdout, flush=True)
    print(run("docker", "logs", "--tail", "150", DIND, check=False, quiet=True, timeout=30).stderr[-12000:], flush=True)
    inner("docker", "compose", "-p", project, "-f", f"{STACK}/docker-compose.yml", "--project-directory", STACK,
          "logs", "--tail", "80", check=False, timeout=60)
    print("::endgroup::", flush=True)


def restart_daemon(i):
    """Odd: a clean stop and start (a reboot). Even: a kill and start (a crash)."""
    if i % 2:
        print(f"Restart {i}: stopping and starting the Docker daemon under the stack (a reboot)", flush=True)
        run("docker", "restart", "-t", "60", DIND, quiet=True, timeout=120)
    else:
        print(f"Restart {i}: killing and starting the Docker daemon under the stack (a crash)", flush=True)
        run("docker", "kill", DIND, quiet=True, timeout=60)
        run("docker", "start", DIND, quiet=True, timeout=60)


def stack_up(variant, host, images):
    run("docker", "run", "-d", "--privileged", "--tmpfs", "/var/run", "--name", DIND, DIND_IMAGE, quiet=True,
        timeout=300)
    if not wait_daemon():
        raise Failed("the Docker-in-Docker daemon did not start")
    for image in images:
        # Already here after the boot test's `up`; pulled when the script runs on its own.
        if run("docker", "image", "inspect", image, check=False, quiet=True).returncode:
            run("docker", "pull", "-q", image, quiet=True, timeout=600)
    print(f"Copying {len(images)} images into the inner daemon ({DIND_IMAGE.split('@')[0]})", flush=True)
    save = subprocess.Popen(["docker", "save", *images], stdout=subprocess.PIPE)
    try:
        load = subprocess.run(["docker", "exec", "-i", DIND, "docker", "load"], stdin=save.stdout,
                              capture_output=True, text=True, errors="replace", timeout=900)
    except subprocess.TimeoutExpired:
        save.kill()
        save.wait()
        raise Failed("copying the images into the inner daemon did not finish within 15 minutes")
    finally:
        save.stdout.close()
    try:
        saved = save.wait(timeout=60)
    except subprocess.TimeoutExpired:
        save.kill()
        save.wait()
        raise Failed("docker save did not exit after the copy")
    if saved or load.returncode:
        raise Failed(f"copying the images failed: {load.stderr.strip()[-800:]}")

    run("docker", "cp", ".", f"{DIND}:{STACK}", quiet=True)
    if os.path.exists("tls.caddy"):
        inner("sh", "-c", f"printf 'tls internal\\n' > {STACK}/tls.caddy")
    compose = ("docker", "compose", "-p", variant, "-f", f"{STACK}/docker-compose.yml", "--project-directory", STACK)
    if variant == "with-postgres-external":
        # The stand-in for the customer's database, on the stack's network, back after a restart too.
        inner("docker", "run", "-d", "--name", "pg-external", "--restart", "unless-stopped",
              "-e", "POSTGRES_DB=brochdb", "-e", "POSTGRES_USER=broch",
              "-e", "POSTGRES_PASSWORD=boot-test-pg-password", EXTERNAL_PG_IMAGE, quiet=True)
        inner(*compose, "up", "--no-start", quiet=True)
        inner("docker", "network", "connect", f"{variant}_default", "pg-external")
        # Its first start runs initdb. Broch exits if it connects before that ends, and --wait fails on that.
        deadline = time.monotonic() + 120
        while inner("docker", "exec", "pg-external", "pg_isready", "-h", "127.0.0.1", "-U", "broch",
                    check=False, quiet=True, timeout=15).returncode:
            if time.monotonic() > deadline:
                raise Failed("the stand-in database did not accept connections within 2 minutes")
            time.sleep(1)
    inner(*compose, "up", "-d", "--wait", "--wait-timeout", "300", quiet=True, timeout=420)
    if not wait_answers(host, 120):
        raise Failed("the site never answered before any restart, so the test proves nothing")
    print(f"Before any restart: https://{host}/healthz answers 200 through Caddy\n{states(variant)}", flush=True)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    variant = sys.argv[1]
    restarts = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    if restarts < 1:
        sys.exit("::error::restarts must be 1 or more")
    env = env_file(".env")
    host = env.get("BROCH_WILDCARD_HOSTNAME") or sys.exit("::error::.env sets no BROCH_WILDCARD_HOSTNAME")

    run("docker", "rm", "-f", "-v", DIND, check=False, quiet=True)
    try:
        images = run("docker", "compose", "config", "--images", quiet=True).stdout.split()
        if variant == "with-postgres-external":
            images.append(EXTERNAL_PG_IMAGE)
        stack_up(variant, host, sorted(set(images)))
        for i in range(1, restarts + 1):
            restart_daemon(i)
            if not wait_daemon():
                raise Failed(f"the Docker-in-Docker daemon did not come back after restart {i}")
            # No docker compose command from here on: the restart policies alone must bring it back.
            if not wait_answers(host, 300):
                raise Failed(f"after Docker daemon restart {i}, the site did not answer within 5 minutes "
                             "with no intervention")
            print(f"After restart {i}: the site answers\n{states(variant)}", flush=True)
        print(f"OK: {variant} recovered from {restarts} Docker daemon restarts with no intervention", flush=True)
    except Failed as failure:
        diagnostics(variant)
        print(f"::error::{failure}", flush=True)
        sys.exit(1)
    finally:
        run("docker", "rm", "-f", "-v", DIND, check=False, quiet=True, timeout=120)


if __name__ == "__main__":
    main()
