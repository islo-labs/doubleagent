#!/bin/sh
set -eu
version=2.102.0
root=${1:-/tmp/doubleagent-tools}
mkdir -p "$root"
case "$(uname -m)" in x86_64) arch=amd64;; aarch64|arm64) arch=arm64;; *) echo 'unsupported architecture' >&2; exit 1;; esac
archive="$root/gh.tar.gz"
curl --fail --location --silent --show-error "https://github.com/cli/cli/releases/download/v$version/gh_${version}_linux_${arch}.tar.gz" -o "$archive"
curl --fail --location --silent --show-error "https://github.com/cli/cli/releases/download/v$version/gh_${version}_checksums.txt" -o "$root/checksums.txt"
(cd "$root" && expected=$(awk -v f="gh_${version}_linux_${arch}.tar.gz" '$2==f {print $1}' checksums.txt) && test -n "$expected" && echo "$expected  gh.tar.gz" | sha256sum -c - >&2)
tar -xzf "$archive" -C "$root"
rm "$archive"
printf '%s\n' "$root/gh_${version}_linux_${arch}/bin/gh"
