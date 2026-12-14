# Contributing / extending NetHub with your own Claude

You can extend NetHub with your own Claude account, no access to this repository needed. Fork it, then pick whichever way suits you.

## 1. Claude Code on your machine (simplest)
```
git clone https://github.com/<you>/network-management-ui && cd network-management-ui
pip install -r requirements.txt
claude            # Claude Code, signed in with your own account or API key
```
`CLAUDE.md` tells Claude how the project is laid out and what the rules are. Ready-made commands:
`/add-driver <vendor> <paste of the switch's CLI help>` and `/add-feature <description>`. Run `tests/run_all.sh` before you commit.

## 2. Claude in GitHub (@claude on issues and pull requests)
In **your fork**: Settings -> Secrets and variables -> Actions -> add `ANTHROPIC_API_KEY` (your own key; it is never shared with
this repository or other forks). Then comment `@claude add support for <platform>` on an issue or PR in your fork and
the workflow in `.github/workflows/claude.yml` opens or updates a pull request. Only people with write access to the repo can trigger it.
Usage is billed to your key.

## 3. Send it back
Open a pull request to the upstream repo. CI (`.github/workflows/ci.yml`) runs all tests; please keep them green.

## House rules (also in CLAUDE.md)
- Anything that changes a device: dry run by default, backup first, server-built commands, strict input validation.
- Never log, return or commit secrets (community strings, passwords, tokens, webhook URLs).
- State honestly what was and wasn't tested on real hardware.
