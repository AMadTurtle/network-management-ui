"""Cisco, Delta, Quanta, Netgear, Ubiquiti EdgeSwitch and Aruba: Cisco-style SSH shells + SNMP."""
import re

from . import register
from .base import DriverError
from .cli import CliDriver


@register
class CiscoIOS(CliDriver):
    key, vendor, label = "cisco_ios", "Cisco", "Cisco IOS / IOS-XE / NX-OS (SSH + SNMP)"
    notes = "Backup via 'show running-config'; push via config terminal + write memory."
    hints, obj_id_prefix = ("cisco", "nx-os"), "1.3.6.1.4.1.9."
    snmp_ro, snmp_v3 = "RO", True
    lldp_lines = ("lldp run", "no lldp run")
    feature_templates = {"hostname": ("hostname {value}", None), "ntp": ("ntp server {value}", "no ntp server {value}"),
                         "syslog": ("logging host {value}", "no logging host {value}")}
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


@register
class ArubaOS(CliDriver):
    """ArubaOS-Switch (formerly HP ProCurve / ProVision: 2530, 2540, 2930F/M, 3810, 5400R...)."""
    key, vendor, label = "aruba_os", "Aruba", "Aruba / HPE ProCurve switch - ArubaOS-Switch (SSH + SNMP)"
    notes = ("ArubaOS-Switch / ProCurve CLI ('configure', 'no page', 'write memory'). SNMP v2c is set with "
             "'snmp-server community \"X\" operator'. Old firmware may need legacy SSH algorithms (automatic). "
             "For AOS-CX switches (6000/6100/6200/8xxx/10000) use the 'aruba_cx' driver.")
    hints = ("procurve", "arubaos-switch", "aruba 2530", "aruba 2540", "aruba 2930", "aruba 3810", "aruba 5400", "hp j9", "hpe j9", "hp 2", "hp switch")
    obj_id_prefix = "1.3.6.1.4.1.11.2.3.7."
    vlan_rename_style = "aruba_os"
    paging = ["no page"]
    config_enter, config_exit = ["configure"], ["exit"]
    save_cmd = "write memory"
    volatile = CliDriver.volatile + (r"^; ?Ver ", r"^; ?Created on release", r"^;.*Configuration Editor")

    def snmp_plan(self, spec):
        if spec["version"] == "3" or self.vars.get("cli_snmp_lines"):
            return super().snmp_plan(spec)                  # v3 unsupported here; custom lines handled by the base class
        lines = [f'snmp-server community "{spec["community"]}" operator unrestricted']
        if spec.get("location"):
            lines.append(f'snmp-server location "{spec["location"]}"')
        if spec.get("contact"):
            lines.append(f'snmp-server contact "{spec["contact"]}"')
        return lines


@register
class ArubaCX(CliDriver):
    """AOS-CX (Aruba CX 6000/6100/6200/6300/6400/8xxx/10000)."""
    key, vendor, label = "aruba_cx", "Aruba", "Aruba CX switch - AOS-CX (SSH + SNMP)"
    notes = ("AOS-CX CLI ('configure terminal', 'no page', 'write memory'). SNMP must also be enabled on a VRF: the default is "
             "'snmp-server vrf default'; set device var snmp_vrf (e.g. \"mgmt\") if NetHub reaches the switch through another VRF.")
    hints = ("arubaos-cx", "aos-cx", "aruba jl", "aruba cx")
    obj_id_prefix = "1.3.6.1.4.1.47196."
    lldp_lines = ("lldp", "no lldp")
    paging = ["no page"]
    save_cmd = "write memory"
    snmp_quote = True

    def snmp_plan(self, spec):
        if spec["version"] == "3" or self.vars.get("cli_snmp_lines"):
            return super().snmp_plan(spec)
        vrf = str(self.vars.get("snmp_vrf") or "default")
        if not re.match(r"^[A-Za-z0-9_-]{1,32}$", vrf):
            raise DriverError("snmp_vrf: letters, digits, _ and - only")
        lines = [f"snmp-server vrf {vrf}", f"snmp-server community {spec['community']}"]
        if spec.get("location"):
            lines.append(f'snmp-server system-location "{spec["location"]}"')
        if spec.get("contact"):
            lines.append(f'snmp-server system-contact "{spec["contact"]}"')
        return lines
