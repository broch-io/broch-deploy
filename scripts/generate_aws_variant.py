#!/usr/bin/env python3
"""Write the manifest-published aws-vm template variants.

The manifest is JSON syntax in a YAML file, so build.sh needs only Python's stdlib. The one
published variant, Setup (sign-in is set up in the app), is the canonical template unchanged: the
template has no identity parameters to filter. It keeps its own file name and published path, so
the Launch Stack link (aws-vm/setup/shared/shared/latest/template.yaml) stays stable.
"""

import argparse
import json
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AWS_VM = ROOT / "cloudformation/aws-vm"
MANIFEST = AWS_VM / "published_variants.yaml"
SUPPORTED = {("Setup", "Shared", "Shared")}


def variants(path=MANIFEST):
    entries = json.loads(Path(path).read_text())
    if not isinstance(entries, list) or not entries:
        raise ValueError("published variants must be a nonempty list")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"auth", "db", "dns"}:
            raise ValueError(f"invalid variant entry: {entry!r}")
        key = (entry["auth"], entry["db"], entry["dns"])
        if key in seen or key not in SUPPORTED:
            raise ValueError(f"duplicate or unsupported variant: {key}")
        seen.add(key)
    return entries


def filename(entry):
    return "template-" + "-".join(entry[k].lower() for k in ("auth", "db", "dns")) + ".yaml"


def render(text, entry):
    if (entry["auth"], entry["db"], entry["dns"]) not in SUPPORTED:
        raise ValueError(f"unsupported axis values: {entry}")
    return text


def self_test():
    entries = variants()
    assert [filename(e) for e in entries] == ["template-setup-shared-shared.yaml"], entries
    source = (AWS_VM / "template.yaml").read_text()
    assert render(source, entries[0]) == source
    for bad in ({"auth": "Auth0", "db": "Shared", "dns": "Shared"}, {"auth": "Setup", "db": "Local", "dns": "Shared"}):
        try:
            render(source, bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"render accepted an unsupported variant: {bad}")
    with tempfile.TemporaryDirectory() as tmp:
        for bad in ("[]", "{}", '[{"auth": "Setup", "db": "Shared"}]',
                    '[{"auth": "Setup", "db": "Shared", "dns": "Shared"}, {"auth": "Setup", "db": "Shared", "dns": "Shared"}]',
                    '[{"auth": "Okta", "db": "Shared", "dns": "Shared"}]'):
            path = Path(tmp) / "manifest.yaml"
            path.write_text(bad)
            try:
                variants(path)
            except ValueError:
                pass
            else:
                raise AssertionError(f"manifest accepted: {bad}")
    print(f"generator self-test: {len(entries)} variant and fail-closed cases passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="print generated filenames")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    entries = variants()
    if args.list:
        for entry in entries:
            print(filename(entry))
        return
    if not args.source or not args.output_dir:
        parser.error("--source and --output-dir are required for generation")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        path = args.output_dir / filename(entry)
        path.write_text(render(args.source.read_text(), entry))
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
