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


# ---- WiFi on OpenWrt (uci "wireless" package) ------------------------------------------------------
def parse_uci_show(text):
    """'uci show wireless' -> {section: {"_type": t, option: value}}. List options are joined with spaces."""
    secs = {}
    for ln in text.splitlines():
        m = re.match(r"^wireless\.([^.=]+)(?:\.([^=]+))?=(.*)$", ln.strip())
        if not m:
            continue
        sec, opt, val = m.groups()
        d = secs.setdefault(sec, {})
        if opt is None:
            d["_type"] = val.strip("'")
        else:
            parts = re.findall(r"'((?:[^']|'\\'')*)'", val)
            d[opt] = " ".join(parts) if parts else val.strip("'")
    return secs


def sec_band(radio):
    b = (radio.get("band") or "").lower()
    if b in ("2g", "5g", "6g"):
        return b
    ch = radio.get("channel", "")
    if str(ch).isdigit():
        return "2g" if int(ch) <= 14 else "5g"
    return "5g" if re.match(r"^(VHT|HE|EHT)", radio.get("htmode", "")) else "2g"


ENC_TO_SEC = {"none": "open", "sae": "wpa3", "sae-mixed": "wpa2/wpa3"}


def enc_security(enc):
    if enc in ENC_TO_SEC:
        return ENC_TO_SEC[enc]
    return "wpa2" if enc.startswith(("psk2", "psk-mixed", "psk")) else "other"


def openwrt_wifi(text):
    secs = parse_uci_show(text)
    radios = {k: v for k, v in secs.items() if v.get("_type") == "wifi-device"}
    ssids, rad = [], []
    for k, v in radios.items():
        w = re.sub(r"^[A-Za-z]+", "", v.get("htmode", ""))
        rad.append({"id": k, "label": k, "band": sec_band(v), "channel": v.get("channel", "auto"),
                    "width": w or "", "txpower": v.get("txpower", "auto"), "htmode": v.get("htmode", ""),
                    "disabled": v.get("disabled") == "1"})
    for k, v in secs.items():
        if v.get("_type") != "wifi-iface":
            continue
        r = radios.get(v.get("device"), {})
        enc = v.get("encryption", "none")
        ssids.append({"id": k, "name": v.get("ssid", ""), "enabled": v.get("disabled") != "1", "security": enc_security(enc),
                      "vlan": None, "network": v.get("network", ""), "hidden": v.get("hidden") == "1",
                      "bands": [sec_band(r)] if r else [], "device": v.get("device", ""), "editable": v.get("mode", "ap") == "ap"})
    return {"ssids": ssids, "radios": rad}


UCI_ENC = {"open": ("none", None), "wpa2": ("psk2+ccmp", None), "wpa3": ("sae", "2"), "wpa2/wpa3": ("sae-mixed", "1")}


def openwrt_ssid_lines(state, spec):
    """uci lines to create/update an SSID. state = openwrt_wifi() output. Values are pre-validated (no quotes etc).
    Only 'set' is used (never 'delete'), because 'uci batch' aborts on deleting an option that does not exist."""
    match = spec.get("match") or spec["name"]
    mine = [s for s in state["ssids"] if s["name"] == match and s["editable"]]
    lines = []

    def setopts(sec, existing):
        if existing and spec["name"] != match:
            lines.append(f"set wireless.{sec}.ssid='{spec['name']}'")
        if spec.get("security"):
            enc, pmf = UCI_ENC[spec["security"]]
            lines.append(f"set wireless.{sec}.encryption='{enc}'")
            lines.append(f"set wireless.{sec}.ieee80211w='{pmf or '0'}'")
        if spec.get("passphrase") and spec.get("security") != "open":
            lines.append(f"set wireless.{sec}.key='{spec['passphrase']}'")
        if spec.get("network") and existing:
            lines.append(f"set wireless.{sec}.network='{spec['network']}'")
        if spec.get("hidden") is not None:
            lines.append(f"set wireless.{sec}.hidden='{1 if spec['hidden'] else 0}'")
        if spec.get("enabled") is not None:
            lines.append(f"set wireless.{sec}.disabled='{0 if spec['enabled'] else 1}'")
    if mine:
        for s in mine:
            setopts(s["id"], True)
        return lines
    if not spec.get("security") or (spec["security"] != "open" and not spec.get("passphrase")):
        raise DriverError("creating an SSID needs a security type and (unless open) a passphrase")
    want = {"2g": ("2g",), "5g": ("5g",)}.get(spec.get("bands"), ("2g", "5g"))
    radios = [r for r in state["radios"] if r["band"] in want and not r["disabled"]]
    if not radios:
        raise DriverError("this device has no enabled radio for the requested band")
    import hashlib
    tag = hashlib.sha1(spec["name"].encode()).hexdigest()[:6]
    for r in radios:
        sec = f"nh_{tag}_{re.sub('[^A-Za-z0-9]', '', r['id'])}"
        lines += [f"set wireless.{sec}=wifi-iface", f"set wireless.{sec}.device='{r['id']}'", f"set wireless.{sec}.mode='ap'",
                  f"set wireless.{sec}.ssid='{spec['name']}'", f"set wireless.{sec}.network='{spec.get('network') or 'lan'}'"]
        setopts(sec, False)
    return lines


def openwrt_radio_lines(state, spec):
    r = next((x for x in state["radios"] if x["id"] == spec["radio_id"]), None)
    if not r:
        raise DriverError(f"no radio {spec['radio_id']!r} on this device")
    sec, lines = spec["radio_id"], []
    if spec.get("channel") is not None:
        lines.append(f"set wireless.{sec}.channel='{spec['channel']}'")
    if spec.get("width"):
        pre = re.match(r"^[A-Za-z]*", r["htmode"]).group(0) or ("HT" if r["band"] == "2g" else "VHT")
        lines.append(f"set wireless.{sec}.htmode='{pre}{spec['width']}'")
    if spec.get("txpower") is not None:
        if spec["txpower"] != "auto":
            lines.append(f"set wireless.{sec}.txpower='{spec['txpower']}'")
        elif r["txpower"] != "auto":                 # only delete an option that exists, or uci batch aborts
            lines.append(f"delete wireless.{sec}.txpower")
    return lines


def mask_lines(lines, spec):
    return [re.sub(r"(\.key=)'[^']*'", r"\1'********'", l) for l in lines]


class LinuxDriver(Driver):
    capabilities = {"snmp", "interfaces", "backup", "push", "vlans", "clients", "snmp_setup", "neighbors"}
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
    capabilities = LinuxDriver.capabilities | {"wifi"}

    # ---- WiFi ----
    def _wstate(self):
        rc, out, err = run(self, "uci show wireless")
        if rc:
            raise DriverError(err.strip() or "no wireless configuration on this device (uci show wireless failed)")
        return openwrt_wifi(out)

    def wifi(self):
        return self._wstate()

    def wifi_plan_ssid(self, spec):
        return mask_lines(openwrt_ssid_lines(self._wstate(), spec), spec) + ["uci commit wireless; wifi reload  (clients on the radio reconnect)"]

    def wifi_set_ssid(self, spec):
        lines = openwrt_ssid_lines(self._wstate(), spec)
        if not lines:
            return "nothing to change"
        return self.push(lines, save=True)

    def wifi_plan_radio(self, spec):
        return openwrt_radio_lines(self._wstate(), spec) + ["uci commit wireless; wifi reload  (clients on the radio reconnect)"]

    def wifi_set_radio(self, spec):
        lines = openwrt_radio_lines(self._wstate(), spec)
        return self.push(lines, save=True) if lines else "nothing to change"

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
