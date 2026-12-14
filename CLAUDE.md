# NetHub - guide for Claude Code (and humans)

NetHub is a central network configuration + monitoring panel: Flask + SQLite, a separate poller process, a vanilla-JS UI
(no build step), shipped as one self-extracting `install.sh`. Target: Ubuntu 26.04, internal networks.

## Commands
- Run all tests: `tests/run_all.sh` (each `tests/test_*.py` is a standalone script printing PASS/FAIL; no pytest needed).
- Install deps: `pip install -r requirements.txt` (SNMP uses the net-snmp CLI tools at runtime; tests do not need them).
- Syntax-check the UI: `node --check nethub/web/static/app.js`.
- Build the installer: `./build-installer.sh` -> `dist/install.sh` (never commit `dist/`).
- Try it locally: `NETHUB_DATA_DIR=/tmp/nh NETHUB_DB=/tmp/nh/n.db NETHUB_KEY_FILE=/tmp/nh/k python3 -c "from nethub import cli; cli.add_user('admin','a-long-password')"` then run `create_app()` from `nethub.app`. The `demo` driver simulates a device.

## Layout
- `nethub/app.py` - every REST endpoint (`@api()` decorator = auth; writes need admin + `X-NetHub: 1` header or a bearer token).
- `nethub/drivers/` - one plugin per platform, `@register`-ed and auto-discovered. `base.py` is the contract; `cli.py` (SSH CLI switches), `vendors_cli.py`, `linux_shell.py` (OpenWrt/EdgeOS), `unifi.py`, `opnsense.py`, `demo.py`.
- `nethub/collect.py` (periodic collection kinds: vlans, clients, neighbors), `monitor.py` (polling/alerts), `analyze.py`, `adopt.py`, `vlansync.py`, `wifi.py`, `lldppush.py`, `export.py`, `notify.py` (Matrix/Discord), `snmp.py`, `db.py` (schema), `config.py` (settings defaults).
- `nethub/web/static/app.js` - the whole UI (views.* functions, `NAV` list). `installer.sh.in` + `deploy/` - installer and systemd/nginx files.

## Conventions that matter
- **Safety first for anything that changes a device:** dry run is the default, a config backup is taken before a real change, the run is recorded as a job + event, and commands are built on the server (never accept command text from the client).
- **Secrets:** credentials are Fernet-encrypted at rest; never return, log or put secrets in events/errors/dry-run output (mask them). Never regenerate the key on upgrade.
- **Validate everything that ends up in a device command** (strict regexes, see `adopt.py`). Values read from a device config are untrusted too.
- Capabilities are declared per driver (`capabilities = {...}`); new features gate on `drv.caps()`.
- Add a test for every feature in `tests/` (copy the header of an existing test for the temp DB setup). Mock devices; no network in tests.
- Update `README.md` for user-visible features. Don't claim a device command works unless it was verified on real hardware - say so in the dry-run note or README.

## Common tasks
- New device platform: see `.claude/commands/add-driver.md` (`/add-driver` in Claude Code).
- New collected data / UI page: see `.claude/commands/add-feature.md`.

## Versioning
Bump the version by 0.1 (minor) for every revision pushed - edit `nethub/__init__.py`, rebuild the installer, and mention it in the commit message. Releases are tagged `vX.Y.Z` to match.
