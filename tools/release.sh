#!/usr/bin/env bash
# Build, sign and publish a release:   tools/release.sh [path/to/release-signing.key]
# Needs: openssl, gh (logged in), a clean git tree on main. The version comes from nethub/__init__.py.
set -euo pipefail
cd "$(dirname "$0")/.."
KEY="${1:-release-signing.key}"; [[ -f "$KEY" ]] || { echo "signing key $KEY not found (create one with tools/gen-signing-key.sh)"; exit 1; }
[[ -s release-signers.pem ]] || { echo "release-signers.pem is empty - run tools/gen-signing-key.sh first"; exit 1; }
VERSION="$(python3 -c "import re;print(re.search(r'\"(.+)\"', open('nethub/__init__.py').read()).group(1))")"
TAG="v$VERSION"
[[ -z "$(git status --porcelain)" ]] || { echo "working tree is not clean"; exit 1; }
tests/run_all.sh
./build-installer.sh
openssl pkeyutl -sign -inkey "$KEY" -rawin -in dist/install.sh -out dist/install.sh.sig
# self-check against the pinned public key before publishing
openssl pkey -in "$KEY" -pubout > dist/.pub.pem
openssl pkeyutl -verify -pubin -inkey dist/.pub.pem -rawin -in dist/install.sh -sigfile dist/install.sh.sig >/dev/null
grep -q "$(sed -n 2p dist/.pub.pem)" release-signers.pem || { echo "this key is not listed in release-signers.pem"; exit 1; }
cp dist/install.sh install.sh
git add install.sh && git diff --cached --quiet || git commit -m "Release $TAG installer"
git tag -a "$TAG" -m "NetHub $VERSION" && git push origin HEAD "$TAG"
gh release create "$TAG" dist/install.sh dist/install.sh.sig --title "NetHub $VERSION" --notes "${RELEASE_NOTES:-NetHub $VERSION}"
echo "published $TAG - servers in 'auto' mode pick it up at their next check"
