# Security notes

NetHub is meant for **internal networks**. It holds credentials for your network gear, so treat the server like a jump host.

## Hardening in place
- Credentials are Fernet-encrypted at rest (`/etc/nethub/secret.key`, never regenerated on upgrade); never returned by the API or written to events/logs.
- Sessions: HttpOnly, SameSite=Strict, Secure behind TLS, idle timeout (`NETHUB_IDLE_TIMEOUT`, default 4 h), bound to the password (changing it, or deleting the user, ends the session).
- Login throttling in the app (5 failures / 5 min per IP+user, 20 per IP) and in nginx (10 req/min on `/api/login`); failures and lockouts are audit events. nginx never trusts client `X-Forwarded-For`.
- Writes require admin + `X-NetHub: 1` header (CSRF) or a bearer token. Device changes are dry-run by default, backed up first, and recorded as job + event.
- CSP, frame-ancestors none, Permissions-Policy, COOP/CORP, `server_tokens off`; systemd sandboxing on web, poller and backup units.

## Known limits
- SSH host keys are trusted on first use, then pinned; a changed key is rejected.
- `/etc/nethub/initial-admin.txt` holds the first admin password (root-only). Delete it once stored.
- API tokens do not expire; revoke them in Settings -> Tokens.
- Webhook/Matrix URLs are admin-configurable (an admin can make the server call internal URLs).

## Signed updates
The updater (`/usr/local/sbin/nethub-update`, root) only installs a release when **all** hold:
1. the release has `install.sh` and `install.sh.sig`;
2. the Ed25519 signature verifies against a key in `/etc/nethub/update-signers.pem`;
3. the version embedded in the installer equals the release tag, and is newer than the installed one;
4. no key pinned = nothing is ever applied.

On failure the previous app is restored (`/opt/nethub/app.prev`). The web UI can only drop a request file containing `check` or `apply`; it never passes code to root. Modes: `sudo nethubctl update mode off|notify|auto` (default `notify`).

### Publisher setup (once)
```
tools/gen-signing-key.sh        # creates release-signing.key (keep secret, never commit) + appends the public key to release-signers.pem
git add release-signers.pem && git commit    # servers pin this key at install time
tools/release.sh                # tests, builds, signs, tags and publishes a GitHub release
```
Servers installed *before* the key was committed need one manual re-install to pin it. Anyone who can push to the repo cannot ship updates without the private key.

Report vulnerabilities privately via GitHub security advisories.
