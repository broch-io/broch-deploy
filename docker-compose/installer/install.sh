#!/bin/sh
# Download the newest release of the Compose installer, check it, unpack it and run it.
#
#   curl -fsSL https://raw.githubusercontent.com/broch-io/broch-deploy/main/docker-compose/installer/install.sh | sudo sh
#
# Options of install.py follow "sh -s --". With --print it needs no root. README.md beside this file says more.
# All of it is one { } group, so a shell that gets only a part of it runs nothing.
{
set -eu
umask 022

address=https://raw.githubusercontent.com/broch-io/broch-deploy/main/docker-compose/installer/install.sh
repository=broch-io/broch-deploy

stop() {
  printf '\n%s\n' "$1" >&2
  exit 1
}

only_print=
for argument in "$@"; do
  if [ "$argument" = --print ]; then only_print=yes; fi
done

if [ "$(id -u)" = 0 ]; then
  target=/opt/broch-installer
elif [ -n "$only_print" ]; then
  target=$PWD/broch-installer
else
  options=
  if [ $# -gt 0 ]; then options=" -s -- $*"; fi
  stop "The installer needs root. Run:
  curl -fsSL $address | sudo sh$options
To see what it does first, without root:
  curl -fsSL $address | sh -s -- --print"
fi
parent=${target%/*}

if [ -L "$target" ] || { [ -e "$target" ] && ! { [ -f "$target/install.py" ] && [ -f "$target/BROCH_VERSION" ]; }; }; then
  stop "$target is not an earlier copy of the installer, so it is left alone. Move it away, then run this again."
fi

# The shell's own input is this script when it comes through a pipe, and the installer asks questions.
if ! [ -t 0 ] && ! (: </dev/tty) 2>/dev/null; then
  stop "The installer asks questions, and there is no terminal to ask them on. Run this in a terminal (with ssh, use ssh -t)."
fi

if ! command -v python3 >/dev/null; then
  if [ -n "$only_print" ]; then
    stop "The installer needs Python 3, which this host does not have. Nothing was changed. To install it: sudo apt-get install python3"
  elif ! command -v apt-get >/dev/null; then
    stop "The installer needs Python 3, which this host does not have, and there is no apt-get to install it with."
  fi
  echo "The installer needs Python 3, which this host does not have. Installing it: apt-get update, then apt-get install -y python3"
  apt-get update </dev/null || stop "apt-get update failed. If another apt is running, wait for it and run this again."
  DEBIAN_FRONTEND=noninteractive apt-get install -y -o DPkg::Lock::Timeout=300 python3 </dev/null || stop "Python 3 could not be installed."
fi

work=$(mktemp -d "$parent/.broch-installer.XXXXXX") || stop "Can't write to $parent."
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

if [ -n "${BROCH_INSTALLER_FROM:-}" ]; then
  echo "Taking the installer from $BROCH_INSTALLER_FROM (BROCH_INSTALLER_FROM), not from a release."
  bundle=
  for file in "$BROCH_INSTALLER_FROM"/broch-installer-*.tar; do
    [ -z "$bundle" ] || stop "$BROCH_INSTALLER_FROM holds more than one broch-installer-X.Y.Z.tar."
    bundle=${file##*/}
  done
  cp "$BROCH_INSTALLER_FROM/$bundle" "$BROCH_INSTALLER_FROM/$bundle.sha256" "$work" \
    || stop "$BROCH_INSTALLER_FROM must hold broch-installer-X.Y.Z.tar and its .sha256 file."
else
  # Not releases/latest: the repository has other releases too.
  curl -fsSL -o "$work/releases.json" "https://api.github.com/repos/$repository/releases?per_page=100" \
    || stop "GitHub did not give the list of releases. Try again in a few minutes."
  tag=$(python3 -I -c '
import json, re, sys
found = [re.fullmatch(r"installer-v([0-9]+)\.([0-9]+)\.([0-9]+)", release["tag_name"])
         for release in json.load(open(sys.argv[1], "rb")) if not release["draft"] and not release["prerelease"]]
print(max(((*map(int, match.groups()), match[0]) for match in found if match), default=("",))[-1])
' "$work/releases.json" 2>/dev/null) || stop "GitHub's list of releases can't be read. Try again in a few minutes."
  [ -n "$tag" ] || stop "There is no release of the installer at https://github.com/$repository/releases"
  bundle=broch-installer-${tag#installer-v}.tar
  echo "Downloading $bundle from https://github.com/$repository/releases/tag/$tag"
  for file in "$bundle" "$bundle.sha256"; do
    curl -fsSL -o "$work/$file" "https://github.com/$repository/releases/download/$tag/$file" || stop "$file could not be downloaded."
  done
fi

(cd "$work" && sha256sum -c "$bundle.sha256") || stop "$bundle does not match its checksum, so it was not used. Run this again."
mkdir "$work/new"
tar xf "$work/$bundle" -C "$work/new" --strip-components=1

if [ "$(id -u)" = 0 ]; then
  # The lock install.py holds while it runs: never change the files of a run that has not ended.
  exec 9<"$parent"
  flock -n 9 || stop "Another run of the installer has not ended. Let it end, then run this again."
fi
if [ -e "$target" ]; then mv "$target" "$work/old"; fi
mv "$work/new" "$target"
exec 9<&-
rm -rf "$work"

echo "The installer is in $target and stays there. To run it again: sudo python3 $target/install.py"
[ -t 0 ] || exec </dev/tty
exec python3 "$target/install.py" "$@"
}
