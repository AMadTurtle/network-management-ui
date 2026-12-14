---
description: Add support for a new device platform (driver) to NetHub
argument-hint: <vendor/platform> [paste of CLI help output]
---
Add a NetHub driver for: $ARGUMENTS

1. Read `CLAUDE.md`, `nethub/drivers/base.py`, and the closest existing driver (`vendors_cli.py` for SSH CLI switches, `linux_shell.py` for Linux-based, `opnsense.py` for REST APIs).
2. For a CLI switch, subclass `CliDriver` in `vendors_cli.py`: set `key, vendor, label`, `hints` (sysDescr match), `obj_id_prefix` (enterprise OID), `config_enter/config_exit`, `paging`, `save_cmd`, `snmp_plan`, `vlan_rename_style`, `lldp_lines`. Use the user's pasted `?` help output as the source of truth for syntax; ask for it if missing instead of guessing.
3. Add tests under `tests/` (plans, detection, validation of injected values). Run `tests/run_all.sh`.
4. Document the driver in `README.md`, including what is NOT verified on real hardware.
