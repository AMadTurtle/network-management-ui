"""SNMP via the net-snmp command line tools (apt: snmp). One subprocess per device poll."""
import re
import shutil
import subprocess

IFTABLE = "1.3.6.1.2.1.2.2"
IFXTABLE = "1.3.6.1.2.1.31.1.1"
SYSDESCR, SYSOBJID, SYSUPTIME, SYSNAME = ("1.3.6.1.2.1.1.1.0", "1.3.6.1.2.1.1.2.0",
                                          "1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.1.5.0")
SYSCONTACT, SYSLOCATION = "1.3.6.1.2.1.1.4.0", "1.3.6.1.2.1.1.6.0"
IFNAME = "1.3.6.1.2.1.31.1.1.1.1"
BRIDGE_PORT_IFINDEX = "1.3.6.1.2.1.17.1.4.1.2"     # dot1dBasePortIfIndex
QSTATIC = "1.3.6.1.2.1.17.7.1.4.3.1"               # dot1qVlanStaticTable: .1 name .2 egress .4 untagged
VTP_NAME = "1.3.6.1.4.1.9.9.46.1.3.1.1.4"          # Cisco vtpVlanName
QFDB = "1.3.6.1.2.1.17.7.1.2.2.1.2"                # dot1qTpFdbPort  (vlan.mac6)
BFDB = "1.3.6.1.2.1.17.4.3.1.2"                    # dot1dTpFdbPort  (mac6)
ARP = "1.3.6.1.2.1.4.22.1.2"                       # ipNetToMediaPhysAddress (ifIndex.ip4)
_LINE = re.compile(r"^\.?([\d.]+)\s*(.*)$")
_ENUM = {"up": 1, "down": 2, "testing": 3, "unknown": 4, "dormant": 5, "notpresent": 6, "lowerlayerdown": 7}


class SnmpError(Exception):
    pass


def available():
    return shutil.which("snmpbulkwalk") is not None


def _auth(cred, host, timeout):
    port = cred.get("snmp_port", 161)
    a = ["-t", str(timeout), "-r", "1"]
    ver = str(cred.get("snmp_version", "2c"))
    if ver == "3":
        level = cred.get("snmp_level") or ("authPriv" if cred.get("snmp_priv_pass") else
                                           "authNoPriv" if cred.get("snmp_auth_pass") else "noAuthNoPriv")
        a += ["-v3", "-l", level, "-u", cred.get("snmp_user", "")]
        if cred.get("snmp_auth_pass"):
            a += ["-a", cred.get("snmp_auth_proto", "SHA"), "-A", cred["snmp_auth_pass"]]
        if cred.get("snmp_priv_pass"):
            a += ["-x", cred.get("snmp_priv_proto", "AES"), "-X", cred["snmp_priv_pass"]]
    else:
        a += ["-v", "1" if ver == "1" else "2c", "-c", cred.get("community", "public")]
    return a + [f"udp:{host}:{port}"]


def _run(tool, cred, host, oids, timeout, hexfmt=False):
    exe = shutil.which(tool)
    if not exe:
        raise SnmpError("net-snmp tools missing (apt install snmp)")
    cmd = [exe, "-Onqtex" if hexfmt else "-Onqte"] + _auth(cred, host, timeout) + list(oids)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout * 6 + 20)
    except subprocess.TimeoutExpired:
        raise SnmpError("SNMP timeout")
    if p.returncode != 0 and not p.stdout.strip():
        raise SnmpError((p.stderr or p.stdout or "SNMP failed").strip()[:200])
    return parse(p.stdout)


def parse(text):
    out = {}
    for line in text.splitlines():
        m = _LINE.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def get(cred, host, oids, timeout=3):
    return _run("snmpget", cred, host, oids, timeout)


def walk(cred, host, oids, timeout=3, hexfmt=False):
    return _run("snmpbulkwalk", cred, host, oids, timeout, hexfmt)


def _int(v, default=0):
    if v is None:
        return default
    m = re.search(r"\((\d+)\)", v)
    if m:
        return int(m.group(1))
    if v.lower() in _ENUM:
        return _ENUM[v.lower()]
    m = re.match(r"^-?\d+", v)
    return int(m.group(0)) if m else default


def identity(cred, host, timeout=3):
    r = get(cred, host, [SYSDESCR, SYSOBJID, SYSUPTIME, SYSNAME, SYSCONTACT, SYSLOCATION], timeout)
    return {"sysdescr": r.get(SYSDESCR, ""), "sysobjid": r.get(SYSOBJID, ""),
            "uptime_s": _int(r.get(SYSUPTIME)) // 100, "sysname": r.get(SYSNAME, ""),
            "contact": r.get(SYSCONTACT, ""), "location": r.get(SYSLOCATION, "")}


def interfaces(cred, host, timeout=3):
    """Return interface rows (IF-MIB + IF-MIB ifXTable for 64-bit counters)."""
    raw = walk(cred, host, [IFTABLE, IFXTABLE], timeout)
    col = {}
    for oid, val in raw.items():
        for base, tag in ((IFTABLE + ".1.", "t"), (IFXTABLE + ".1.", "x")):
            if oid.startswith(base):
                c, _, idx = oid[len(base):].partition(".")
                if idx.isdigit():
                    col.setdefault((tag, int(c)), {})[int(idx)] = val
    idxs = sorted(col.get(("t", 1), {}) or col.get(("t", 2), {}))
    g = lambda tag, c, i, d=None: col.get((tag, c), {}).get(i, d)
    rows = []
    for i in idxs:
        speed = _int(g("x", 15, i)) or _int(g("t", 5, i)) // 1_000_000
        rows.append({
            "ifindex": i, "name": g("x", 1, i) or g("t", 2, i) or f"if{i}", "alias": g("x", 18, i, ""),
            "admin": _int(g("t", 7, i)), "oper": _int(g("t", 8, i)), "speed_mbps": speed,
            "in_octets": _int(g("x", 6, i)) or _int(g("t", 10, i)),
            "out_octets": _int(g("x", 10, i)) or _int(g("t", 16, i)),
            "in_errors": _int(g("t", 14, i)), "out_errors": _int(g("t", 20, i)),
            "in_discards": _int(g("t", 13, i)), "out_discards": _int(g("t", 19, i)),
        })
    return rows


# ---- tables: VLANs, MAC (FDB) table, ARP ---------------------------------------------------------
def table(raw, base):
    """{index-suffix: value} for every row of the table column `base`."""
    pre = base + "."
    return {k[len(pre):]: v for k, v in raw.items() if k.startswith(pre)}


def hex_bytes(v):
    return [int(x, 16) for x in re.findall(r"\b[0-9A-Fa-f]{2}\b", v or "")]


def bitmap_ports(v):
    """PortList bitmap (MSB first, bit 1 = bridge port 1) -> set of bridge port numbers."""
    return {i * 8 + b + 1 for i, byte in enumerate(hex_bytes(v)) for b in range(8) if byte & (0x80 >> b)}


def _natkey(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def bridge_ports(cred, host, timeout=3):
    """bridge port number -> interface name"""
    raw = walk(cred, host, [BRIDGE_PORT_IFINDEX, IFNAME], timeout)
    names = {int(k): v for k, v in table(raw, IFNAME).items() if k.isdigit()}
    return {int(p): names.get(_int(i), f"if{_int(i)}") for p, i in table(raw, BRIDGE_PORT_IFINDEX).items() if p.isdigit()}


def vlans(cred, host, timeout=3):
    """[{vlan_id, name, tagged:[ports], untagged:[ports]}] from Q-BRIDGE-MIB (Cisco VTP names as fallback)."""
    pm = bridge_ports(cred, host, timeout)
    names = {int(k): v for k, v in table(walk(cred, host, [QSTATIC + ".1"], timeout), QSTATIC + ".1").items() if k.isdigit()}
    if not names:
        names = {int(k.split(".")[-1]): v for k, v in table(walk(cred, host, [VTP_NAME], timeout), VTP_NAME).items()
                 if k.split(".")[-1].isdigit()}
    bits = walk(cred, host, [QSTATIC + ".2", QSTATIC + ".4"], timeout, hexfmt=True)
    egress = {int(k): bitmap_ports(v) for k, v in table(bits, QSTATIC + ".2").items() if k.isdigit()}
    untag = {int(k): bitmap_ports(v) for k, v in table(bits, QSTATIC + ".4").items() if k.isdigit()}
    out = []
    for vid in sorted(set(names) | set(egress)):
        e, u = egress.get(vid, set()), untag.get(vid, set())
        nm = lambda ps: sorted({pm.get(p, f"port{p}") for p in ps}, key=_natkey)
        out.append({"vlan_id": vid, "name": names.get(vid, ""), "untagged": nm(u & e if e else u), "tagged": nm(e - u)})
    return out


def _mac(parts):
    return ":".join("%02x" % int(x) for x in parts)


def fdb(cred, host, timeout=3):
    """Learned MACs: [{mac, vlan, port}] (Q-BRIDGE first, classic BRIDGE-MIB fallback)."""
    pm = bridge_ports(cred, host, timeout)
    rows = []
    for k, v in table(walk(cred, host, [QFDB], timeout), QFDB).items():
        p = k.split(".")
        bp = _int(v)
        if len(p) == 7 and bp in pm:
            rows.append({"mac": _mac(p[1:]), "vlan": int(p[0]), "port": pm[bp]})
    if not rows:
        for k, v in table(walk(cred, host, [BFDB], timeout), BFDB).items():
            p = k.split(".")
            bp = _int(v)
            if len(p) == 6 and bp in pm:
                rows.append({"mac": _mac(p), "vlan": None, "port": pm[bp]})
    return rows


def arp(cred, host, timeout=3):
    """[{ip, mac, port}] from the IP-MIB ARP cache."""
    names = {int(k): v for k, v in table(walk(cred, host, [IFNAME], timeout), IFNAME).items() if k.isdigit()}
    rows = []
    for k, v in table(walk(cred, host, [ARP], timeout, hexfmt=True), ARP).items():
        p = k.split(".")
        b = hex_bytes(v)
        if len(p) == 5 and len(b) == 6 and any(b):
            rows.append({"ip": ".".join(p[1:]), "mac": ":".join("%02x" % x for x in b), "port": names.get(int(p[0]), f"if{p[0]}")})
    return rows
