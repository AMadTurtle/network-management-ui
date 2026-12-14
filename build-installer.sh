#!/usr/bin/env bash
# Builds dist/install.sh: installer.sh.in + base64(tar.gz of the application).
set -euo pipefail
cd "$(dirname "$0")"
VERSION="$(python3 -c "import re;print(re.search(r'\"(.+)\"', open('nethub/__init__.py').read()).group(1))")"
mkdir -p dist; stage="$(mktemp -d)"; trap 'rm -rf "$stage"' EXIT
mkdir "$stage/nethub"
tar --exclude='__pycache__' --exclude='*.pyc' -C nethub -cf - . | tar -C "$stage/nethub" -xf -
cp -r deploy requirements.txt README.md "$stage/"
[[ -f release-signers.pem ]] && cp release-signers.pem "$stage/"
{ sed "s/@VERSION@/$VERSION/" installer.sh.in
  tar czf - --owner=0 --group=0 -C "$stage" . | base64 -w 76
} > dist/install.sh
chmod 755 dist/install.sh
bash -n dist/install.sh && echo "built dist/install.sh ($(du -h dist/install.sh | cut -f1)), version $VERSION"
