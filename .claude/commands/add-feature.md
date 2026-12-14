---
description: Add a feature (API + UI + tests) to NetHub following the project conventions
argument-hint: <feature description>
---
Implement: $ARGUMENTS

Follow `CLAUDE.md`. Typical shape: a module in `nethub/` for the logic, endpoint(s) in `nethub/app.py` with `@api()`, a view or button in `nethub/web/static/app.js`
(run `node --check` on it), a test in `tests/`, a README section. Anything that changes devices: dry run default, backup first, job + event, server-built commands.
Run `tests/run_all.sh` before finishing.
