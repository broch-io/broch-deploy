#!/usr/bin/env python3
"""Run the configuration contract check (scripts/config-contract.py) locally, on the templates your
change affects: the Broch image the repository pins judges only the targets whose files differ from
the branch you will merge into. `make contract` runs this where the Makefile is present.

  python3 scripts/contract-local.py                  # targets affected by your changes vs the base branch
  python3 scripts/contract-local.py --all            # every target
  python3 scripts/contract-local.py --target cloudformation/aws-vm --target docker-compose/with-postgres
  python3 scripts/contract-local.py --list           # only say which targets would run

"Your changes" are committed, staged, unstaged and untracked files compared with the merge-base of HEAD
and --base (default: origin/main). Bicep targets ask Azure, so they run only when CONTRACT_AZURE_RESOURCE_GROUP
names a resource group to validate in and `az` is logged in; otherwise they are skipped with a notice
(naming one with --target without those is an error). Needs docker, and cfn-lint for the CloudFormation
targets.

Which targets are "affected" is decided per file (scripts/config-contract.py --affected), so this is
narrower than a CI run, which judges every target once the check itself or the Broch pin changes: a pass
here is not a promise that the full run passes, only that the templates you touched agree with Broch.

About how long it takes (a 12-core machine, Broch image already pulled, targets run one after another):
one compose target, about 5 minutes (about 4 of them the case check every run starts with).
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRACT = os.path.join(ROOT, "scripts", "config-contract.py")
# The first Broch release whose image carries --describe-config / --check-config (the same threshold
# .github/actions/broch-image/action.yml applies in CI).
FIRST_IMAGE = (1, 35, 0)
DEFAULT_BASE = "origin/main"
# Setup (the image pull) gets its own bound, apart from the long contract run.
SETUP_TIMEOUT = 1800


def git(*args: str) -> str:
    # Without a caller's GIT_DIR / GIT_INDEX_FILE (a git hook sets them), which would override cwd.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    r = subprocess.run(["git", *args], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed:\n{r.stderr.strip()}")
    return r.stdout


def changed_files(base: str) -> list[str]:
    """Paths that differ from the merge-base of HEAD and `base`: committed, staged, unstaged, untracked."""
    merge_base = git("merge-base", "HEAD", base).strip()
    paths: list[str] = []
    for diff in (["diff"], ["diff", "--cached"]):  # the working tree, and what is staged on its own
        paths += git(*diff, "--no-renames", "--name-only", "-z", merge_base).split("\0")
    paths += git("ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return sorted({p for p in paths if p})


def run_quiet(cmd: list[str], what: str) -> None:
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=SETUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"{what} timed out after {SETUP_TIMEOUT // 60} minutes")
    if r.returncode != 0:
        raise SystemExit(f"{what} failed:\n{r.stdout[-2000:]}{r.stderr[-2000:]}")


def load_contract():
    """scripts/config-contract.py as a module: the same target list and --affected rules."""
    spec = importlib.util.spec_from_file_location("config_contract", CONTRACT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pinned_image(override: str | None) -> str:
    if override:
        return override
    with open(os.path.join(ROOT, "scripts", "BROCH_VERSION"), encoding="utf-8") as f:
        pin = f.read().strip()
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", pin)
    if not m:
        raise SystemExit(f"scripts/BROCH_VERSION is not a version: {pin!r}")
    if tuple(map(int, m.groups())) < FIRST_IMAGE:
        raise SystemExit(f"Broch {pin} predates --check-config; pass --image with a newer image")
    return f"ghcr.io/broch-io/broch:{pin}"


def azure_ready(resource_group_env: str) -> str | None:
    """Why Bicep targets can't run here, or None when they can."""
    if not os.environ.get(resource_group_env):
        return f"{resource_group_env} is not set"
    if not shutil.which("az"):
        return "az is not installed"
    if subprocess.run(["az", "account", "show"], capture_output=True).returncode != 0:
        return "az is not logged in"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default=DEFAULT_BASE, help="the branch your change will merge into (default: %(default)s); "
                                                             "only used to find the affected targets, so not with --all or --target")
    parser.add_argument("--image", help="the Broch image to judge with (default: the release scripts/BROCH_VERSION pins)")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--all", action="store_true", help="every target, not only the affected ones")
    which.add_argument("--target", action="append", help="exactly these targets (repeatable)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--list", action="store_true", help="print the targets that would run and stop")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # in order with the check's own output

    contract = load_contract()
    spec = contract.load_targets()
    specs = spec["targets"]
    if args.target:
        unknown = [t for t in args.target if t not in specs]
        if unknown:
            raise SystemExit(f"unknown target(s): {unknown}; known: {list(specs)}")
        targets = args.target
        print(f"Targets named: {len(targets)}")
    elif args.all:
        targets = list(specs)
        print(f"Every target: {len(targets)}")
    else:
        changed = changed_files(args.base)
        print(f"{len(changed)} file(s) differ from the merge-base with {args.base}")
        targets = contract.affected(spec, changed)
    if not targets:
        print("No targets to check: nothing you changed is judged by the contract.")
        return

    bicep = [t for t in targets if specs[t]["kind"] == "bicep"]
    if bicep:
        why = azure_ready(specs[bicep[0]]["resource_group_env"])
        if why and args.list:
            print(f"Note: the Bicep target(s) {bicep} would not run here: {why}.")
        elif why:
            if args.target:
                raise SystemExit(f"can't check the Bicep target(s) {bicep}: {why}")
            print(f"Skipping the Bicep target(s) {bicep}: {why}.")
            targets = [t for t in targets if t not in bicep]
    if not targets:
        print("Nothing left to check here: only Bicep targets are affected, and they need Azure.")
        return
    print("Targets:\n" + "\n".join(f"  - {t}" for t in targets))
    if args.list:
        return

    missing = [] if shutil.which("docker") else ["docker (for judging with the Broch image)"]
    if any(t.startswith("cloudformation/") for t in targets) and importlib.util.find_spec("cfnlint") is None:
        missing.append(f"cfn-lint (for the CloudFormation targets; pip install cfn-lint=={contract.CFN_LINT_VERSION})")
    if missing:
        raise SystemExit("missing tools: " + ", ".join(missing))

    image = pinned_image(args.image)
    started = time.time()
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode != 0:
        print(f"Pulling {image} ...")
        run_quiet(["docker", "pull", image], f"docker pull {image}")

    # One run for every target, so the derived cases are checked once, as in CI's own `cases` job.
    cmd = [sys.executable, CONTRACT, "--oracle", f"docker:{image}", "--workers", str(args.workers)]
    for t in targets:
        cmd += ["--target", t]
    rc = subprocess.run(cmd, cwd=ROOT).returncode
    minutes = (time.time() - started) / 60
    verdict = "agree with Broch" if rc == 0 else "FAILED (disagreements or an error, see above)"
    print(f"\nContract: {len(targets)} target(s) {verdict}, judged by {image}, in {minutes:.1f} min.")
    sys.exit(rc)


if __name__ == "__main__":
    main()
