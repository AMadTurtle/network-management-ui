"""OpenWrt and Ubiquiti EdgeOS (Vyatta): Linux shells driven with plain SSH exec."""
import re
import time

from . import register
from .base import Driver, DriverError
from .cli import connect_from


def run(driver, cmd, stdin=None, timeout=30):
    c = connect_from(driver)
    try:
        i, o, e = c.exec_command(cmd, timeout=timeout)
        if stdin:
            i.write(stdin)
            i.channel.shutdown_write()
        out, err = o.read().decode("utf-8", "replace"), e.read().decode("utf-8", "replace")
        rc = o.channel.recv_exit_status()
        return rc, out, err
    finally:
        c.close()


def proc_net_dev_to_ifaces(text):
    rows = []
    for i, ln in enumerate(l for l in text.splitlines() if ":" in l and "|" not in l):
        name, _, rest = ln.partition(":")
        f = rest.split()
        if len(f) < 16:
            continue
        rows.append({"ifindex": i + 1, "name": name.strip(), "alias": "", "admin": 1, "oper": 0,
                     "speed_mbps": 0, "in_octets": int(f[0]), "in_errors": int(f[2]),
                     "in_discards": int(f[3]), "out_octets": int(f[8]), "out_errors": int(f[10]),
                     "out_discards": int(f[11])})
    return rows


def parse_arp(text):
    rows = []
    for ln in text.splitlines()[1:]:
        f = ln.split()
        if len(f) >= 6 and f[2] == "0x2" and f[3] != "00:00:00:00:00:00":
            rows.append({"ip": f[0], "mac": f[3].lower(), "port": f[5], "kind": "arp"})
    return rows


def parse_leases(text):
    """dnsmasq/odhcpd leases: 'expiry mac ip hostname clientid'"""
    out = {}
    for ln in text.splitlines():
        f = ln.split()
        if len(f) >= 4:
            out[f[1].lower()] = f[3] if f[3] != "*" else ""
    return out


class LinuxDriver(Driver):
    capabilities = {"snmp", "interfaces", "backup", "push", "vlans", "clients", "snmp_setup"}
    leases_file = None

    def clients(self):
        rc, out, err = run(self, "cat /proc/net/arp" + (f"; echo ===; cat {self.leases_file} 2>/dev/null" if self.leases_file else ""))
        if rc:
            raise DriverError(err.strip() or "could not read ARP table")
        arp, _, leases = out.partition("===")
        names = parse_leases(leases) if leases else {}
        return [dict(r, hostname=names.get(r["mac"], "")) for r in parse_arp(arp)]

    def interfaces(self):
        if self.has_snmp():
            return super().interfaces()
        rc, out, err = run(self, "cat /proc/net/dev; for i in /sys/class/net/*; do "
                                 "echo \"$(basename $i) $(cat $i/operstate 2>/dev/null) $(cat $i/speed 2>/dev/null)\"; done")
        if rc:
            raise DriverError(err.strip() or "ssh command failed")
        dev_part = "\n".join(l for l in out.splitlines() if ":" in l)
        rows = proc_net_dev_to_ifaces(dev_part)
        state = {}
        for l in out.splitlines():
            p = l.split()
            if ":" not in l and 2 <= len(p) <= 3:
                state[p[0]] = (p[1], p[2] if len(p) > 2 else "0")
        for r in rows:
            st, sp = state.get(r["name"], ("unknown", "0"))
            r["oper"] = 1 if st == "up" else 2
            r["speed_mbps"] = int(sp) if sp.lstrip("-").isdigit() and int(sp) > 0 else 0
        return rows


@register
class OpenWrt(LinuxDriver):
    key, vendor, label = "openwrt_ssh", "OpenWrt", "OpenWrt router/AP (SSH, optional SNMP)"
    notes = ("Backup: 'uci export'. Push: lines are fed to 'uci batch', then 'uci commit' and "
             "'reload_config' (override with var apply_cmd). Test with a dry run first.")
    hints = ("openwrt",)
    leases_file = "/tmp/dhcp.leases"

    def identify(self):
        info = super().identify() if self.has_snmp() else {}
        try:
            rc, out, _ = run(self, "ubus call system board 2>/dev/null || cat /etc/openwrt_release")
            m = re.search(r'"description":\s*"([^"]+)"', out) or re.search(r"DISTRIB_DESCRIPTION='([^']+)'", out)
            if m:
                info["firmware"] = m.group(1)
            m = re.search(r'"model":\s*"([^"]+)"', out)
            if m:
                info["model"] = m.group(1)
            rc, up, _ = run(self, "cut -d. -f1 /proc/uptime")
            if up.strip().isdigit():
                info["uptime_s"] = int(up)
        except DriverError:
            raise
        return info

    def snmp_plan(self, spec):
        if spec["version"] == "3":
            raise DriverError("OpenWrt: automatic SNMPv3 setup is not supported - use v2c")
        lines = ["install snmpd if missing (apk add snmpd, or opkg install snmpd) - the router needs internet access",
                 f"uci set snmpd.<com2sec sections>.community='{spec['community']}'  (source: default)"]
        if spec.get("location"):
            lines.append(f"uci set snmpd.@system[0].sysLocation='{spec['location']}'")
        if spec.get("contact"):
            lines.append(f"uci set snmpd.@system[0].sysContact='{spec['contact']}'")
        lines.append("uci commit snmpd; /etc/init.d/snmpd enable; /etc/init.d/snmpd restart")
        return lines

    def snmp_apply(self, spec, save=True):
        c, loc, con = spec["community"], spec.get("location", ""), spec.get("contact", "")
        script = f"""
command -v snmpd >/dev/null 2>&1 || {{ apk add snmpd >/dev/null 2>&1 || {{ opkg update >/dev/null 2>&1 && opkg install snmpd >/dev/null 2>&1; }}; }}
command -v snmpd >/dev/null 2>&1 || {{ echo 'snmpd package could not be installed (does the router have internet access?)' >&2; exit 3; }}
for s in $(uci show snmpd 2>/dev/null | grep -E '=com2sec6?$' | cut -d= -f1); do uci set "$s.community={c}"; uci set "$s.source=default"; done
[ -n '{loc}' ] && uci -q set 'snmpd.@system[0].sysLocation={loc}'
[ -n '{con}' ] && uci -q set 'snmpd.@system[0].sysContact={con}'
uci commit snmpd && /etc/init.d/snmpd enable && /etc/init.d/snmpd restart
echo snmpd configured
"""
        rc, out, err = run(self, "sh -s", stdin=script, timeout=180)
        if rc:
            raise DriverError("OpenWrt SNMP setup failed: " + (err.strip() or out.strip() or f"exit {rc}")[-300:])
        return out.strip()

    def get_config(self):
        rc, out, err = run(self, "uci export")
        if rc:
            raise DriverError(err.strip() or "uci export failed")
        return self.normalize(out)

    def push(self, lines, save=True):
        apply_cmd = self.opt("apply_cmd", "reload_config")
        script = "\n".join(l.strip() for l in lines if l.strip() and not l.startswith("#"))
        rc, out, err = run(self, "uci batch", stdin=script + "\n")
        if rc:
            run(self, "uci revert")
            raise DriverError(f"uci batch failed (reverted): {err.strip()}")
        rc, out2, err2 = run(self, f"uci commit && {apply_cmd}" if save else "uci commit")
        if rc:
            raise DriverError(f"commit/apply failed: {err2.strip()}")
        return (out + out2).strip() or "ok"


@register
class EdgeOS(LinuxDriver):
    key, vendor, label = "ubiquiti_edgeos", "Ubiquiti", "Ubiquiti EdgeRouter / EdgeOS (SSH + SNMP)"
    notes = "Backup: 'show configuration commands'. Push: set/delete lines, commit, save."
    hints = ("edgeos", "edgerouter", "ubnt")
    obj_id_prefix = "1.3.6.1.4.1.41112."
    volatile = (r"^$",)

    def snmp_plan(self, spec):
        if spec["version"] == "3":
            raise DriverError("EdgeOS: automatic SNMPv3 setup is not supported - use v2c")
        lines = [f"set service snmp community {spec['community']} authorization ro"]
        if spec.get("location"):
            lines.append(f"set service snmp location '{spec['location']}'")
        if spec.get("contact"):
            lines.append(f"set service snmp contact '{spec['contact']}'")
        return lines

    def get_config(self):
        rc, out, err = run(self, "/bin/vbash -ic 'show configuration commands' 2>/dev/null")
        if rc or not out.strip():
            raise DriverError(err.strip() or "could not read EdgeOS configuration")
        return self.normalize(out)

    def push(self, lines, save=True):
        body = "\n".join(l.strip() for l in lines if l.strip() and not l.startswith("#"))
        script = ("source /opt/vyatta/etc/functions/script-template\nconfigure\n" + body +
                  "\ncommit\n" + ("save\n" if save else "") + "exit\n")
        rc, out, err = run(self, "/bin/vbash -s", stdin=script, timeout=90)
        if rc or re.search(r"(?i)(commit failed|error|invalid)", out + err):
            raise DriverError("EdgeOS rejected the change:\n" + (out + err).strip()[-600:])
        return out.strip() or "ok"
