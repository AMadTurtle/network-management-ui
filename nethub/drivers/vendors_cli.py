"""Cisco, Delta, Quanta, Netgear and Ubiquiti EdgeSwitch: Cisco-style SSH shells + SNMP."""
from . import register
from .cli import CliDriver


@register
class CiscoIOS(CliDriver):
    key, vendor, label = "cisco_ios", "Cisco", "Cisco IOS / IOS-XE / NX-OS (SSH + SNMP)"
    notes = "Backup via 'show running-config'; push via config terminal + write memory."
    hints, obj_id_prefix = ("cisco", "nx-os"), "1.3.6.1.4.1.9."
    snmp_ro, snmp_v3 = "RO", True
    volatile = CliDriver.volatile + (r"^! ?Time:", r"^\s*!\s*Last", r"^ntp clock")


@register
class DeltaCli(CliDriver):
    vlan_rename_style = "fastpath"
    key, vendor, label = "delta_cli", "Delta", "Delta Electronics managed switch (SSH + SNMP)"
    notes = ("MulanV2 / FASTPATH-style CLI (prompt like '(MulanV2) (Config)#'): 'configure' enters config mode. "
             "Different firmware? Override per device via vars, e.g. "
             '{"cli_config_enter":["configure terminal"],"cli_save_cmd":"write memory"}.')
    hints = ("delta electronics", "delta networks", "delta dvs", "delta dms", "mulan")
    snmp_quote = True
    config_enter, config_exit = ["configure"], ["exit"]


@register
class QuantaCli(CliDriver):
    vlan_rename_style = "fastpath"
    key, vendor, label = "quanta_cli", "Quanta", "QuantaMesh switch (SSH + SNMP)"
    notes = ("QuantaMesh (ICOS/FASTPATH-style CLI). Switches running other NOS builds may need cli_* "
             "overrides in device vars.")
    hints = ("quanta", "quantamesh")
    snmp_quote = True
    config_enter, config_exit = ["configure"], ["exit"]
    paging = ["terminal length 0"]

    def snmp_plan(self, spec):
        # This ICOS build has no one-line "community <name> ro": the name is added first, then access
        # mode and enablement are separate keywords ("snmp-server community ?" on the switch).
        if spec["version"] != "2c" or self.vars.get("cli_snmp_lines"):
            return super().snmp_plan(spec)
        c = spec["community"]
        lines = [f"snmp-server community {c}", f"snmp-server community ro {c}", f"snmp-server community mode {c}"]
        if spec.get("location"):
            lines.append(f'snmp-server location "{spec["location"]}"')
        if spec.get("contact"):
            lines.append(f'snmp-server contact "{spec["contact"]}"')
        return lines


@register
class NetgearCli(CliDriver):
    vlan_rename_style = "fastpath"
    key, vendor, label = "netgear_cli", "Netgear", "Netgear managed switch M-series (SSH + SNMP)"
    notes = ("M4xxx/M5xxx/FASTPATH CLI over SSH. Web-only 'Smart' switches have no CLI: use credentials "
             "without a username and the device is monitored over SNMP only.")
    hints, obj_id_prefix = ("netgear", "prosafe", "gs7", "m4300", "m4250"), "1.3.6.1.4.1.4526."
    snmp_quote = True
    config_enter, config_exit = ["configure"], ["exit"]
    volatile = CliDriver.volatile + (r"^!Current Configuration", r"^!System Description", r"^!System Software")

    def caps(self):  # SNMP-only when no SSH login is configured
        return set(self.capabilities) if self.cred.get("username") else {"snmp", "interfaces", "vlans", "clients"}


@register
class UbiquitiEdgeSwitch(CliDriver):
    vlan_rename_style = "fastpath"
    key, vendor, label = "ubiquiti_edgeswitch", "Ubiquiti", "Ubiquiti EdgeSwitch (SSH + SNMP)"
    notes = "EdgeSwitch CLI (Cisco-like)."
    hints = ("edgeswitch", "edgeos switch")
    snmp_quote = True
    config_enter, config_exit = ["configure"], ["exit"]
    paging = ["terminal length 0"]
    obj_id_prefix = "1.3.6.1.4.1.41112."
