#!/usr/bin/env bash
# Create the release signing key pair (Ed25519). Run once, on YOUR machine, and keep release-signing.key private and backed up.
# The public half is written to release-signers.pem; commit that file - installers pin it on first install.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -e release-signing.key ]] && { echo "release-signing.key already exists - refusing to overwrite"; exit 1; }
umask 077
openssl genpkey -algorithm ed25519 -out release-signing.key
openssl pkey -in release-signing.key -pubout >> release-signers.pem
echo "private key: release-signing.key  (never commit it; it is in .gitignore)"
echo "public key appended to release-signers.pem - commit and push that file, then cut a release with tools/release.sh"
