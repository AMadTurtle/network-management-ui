"""Configuration suite for Aruba switches (ArubaOS-Switch / ProCurve = dialect 'os', AOS-CX = dialect 'cx').
Every operation has validated parameters and a server-side command builder per dialect. Nothing here is verified on real hardware;
the dry run shows the exact commands first. Where a platform has no safe equivalent the operation is simply not offered for it."""
import ipaddress
import re

from . import core, features

PORT = re.compile(r"^[A-Za-z]{0,3}\d{1,3}(?:/\d{1,3}){0,2}$")
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
TEXT = re.compile(r"^[A-Za-z0-9 _.,@/#()+:-]{1,64}$")
HOST = re.compile(r"^[A-Za-z0-9._-]{1,253}$")
HOSTNAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,62}$")


def v_vlan(x):
    n = int(str(x))
    if not 1 <= n <= 4094:
        raise ValueError("VLAN id must be 1-4094")
    return str(n)


def v_int(lo, hi):
    def f(x):
        n = int(str(x))
        if not lo <= n <= hi:
            raise ValueError(f"must be {lo}-{hi}")
        return str(n)
    return f


def v_ports(x):
    """'1/1, 1/3-1/6' -> ['1/1', '1/3-1/6'] (one config block per item)."""
    items = [i.strip() for i in str(x).split(",") if i.strip()]
    if not items or len(items) > 24:
        raise ValueError("give 1-24 ports, e.g. 1/1, 1/3-1/6")
    for i in items:
        a = i.split("-")
        if len(a) > 2 or not all(PORT.match(t) for t in a):
            raise ValueError(f"bad port {i!r}")
    return items


def v_re(rx, msg):
    def f(x):
        x = str(x).strip()
        if not rx.match(x):
            raise ValueError(msg)
        return x
    return f


def v_ip(x):
    return str(ipaddress.ip_address(str(x).strip()))


def v_cidr(x):
    return str(ipaddress.ip_interface(str(x).strip()).with_prefixlen)


def v_net(x):
    return str(ipaddress.ip_network(str(x).strip(), strict=True))


def v_sel(*opts):
    def f(x):
        if x not in opts:
            raise ValueError("choose one of: " + ", ".join(opts))
        return x
    return f


V = {"vlan": v_vlan, "ports": v_ports, "ip": v_ip, "cidr": v_cidr, "net": v_net,
     "host": v_re(HOST, "letters, digits, dot, dash only"), "hostname": v_re(HOSTNAME, "letters, digits, dash; must start with a letter"),
     "name": v_re(NAME, "1-32 of letters, digits, dot, dash, underscore (no spaces)"),
     "text": v_re(TEXT, "1-64 chars: letters, digits, space and _ . , @ / # ( ) + : - only")}


def P(name, label, type_, **kw):
    d = {"name": name, "label": label, "type": type_}
    d.update(kw)
    return d


def blocks(ports, head, body, cx_head=None):
    """One 'interface X' block per port item."""
    out = []
    for p in ports:
        out += [head(p), *body, "exit"]
    return out


def q(t):
    return f'"{t}"'


# key -> group, label, description, params, builders {dialect: fn(params)->lines}, risky
OPS = {}


def op(key, group, label, desc, params, os=None, cx=None, risky=False):
    OPS[key] = {"group": group, "label": label, "desc": desc, "params": params, "build": {k: v for k, v in (("os", os), ("cx", cx)) if v}, "risky": risky}


# ---- system -------------------------------------------------------------
op("hostname", "System", "Hostname", "Set the switch name.", [P("name", "Hostname", "hostname")],
   os=lambda p: [f"hostname {q(p['name'])}"], cx=lambda p: [f"hostname {p['name']}"])
op("dns", "System", "DNS server", "Add or remove a DNS server.", [P("server", "Server IP", "ip"), P("mode", "Action", "select", options=["add", "remove"])],
   os=lambda p: [f"ip dns server-address priority 1 {p['server']}"] if p["mode"] == "add" else [f"no ip dns server-address priority 1 {p['server']}"],
   cx=lambda p: [("" if p["mode"] == "add" else "no ") + f"ip dns server-address {p['server']}"])
op("ntp", "System", "NTP / time server", "Add or remove a time server (enables time sync).", [P("server", "Server address", "host"), P("mode", "Action", "select", options=["add", "remove"])],
   os=lambda p: ["timesync sntp", "sntp unicast", f"sntp server priority 1 {p['server']}"] if p["mode"] == "add" else [f"no sntp server {p['server']}"],
   cx=lambda p: [f"ntp server {p['server']}", "ntp enable"] if p["mode"] == "add" else [f"no ntp server {p['server']}"])
op("syslog", "System", "Syslog server", "Send logs to a collector (add or remove).", [P("server", "Server address", "host"), P("mode", "Action", "select", options=["add", "remove"])],
   os=lambda p: [("" if p["mode"] == "add" else "no ") + f"logging {p['server']}"],
   cx=lambda p: [("" if p["mode"] == "add" else "no ") + f"logging {p['server']}"])
op("ssh", "System", "SSH access", "Turn the SSH server on.", [],
   os=lambda p: ["ip ssh"], cx=lambda p: ["ssh server vrf default"])

# ---- VLANs ---------------------------------------------------------------
op("vlan_create", "VLANs", "Create / rename VLAN", "Create a VLAN or change its name.", [P("vlan", "VLAN id", "vlan"), P("name", "Name", "name")],
   os=lambda p: [f"vlan {p['vlan']}", f"name {q(p['name'])}", "exit"], cx=lambda p: [f"vlan {p['vlan']}", f"name {p['name']}", "exit"])
op("vlan_delete", "VLANs", "Delete VLAN", "Remove a VLAN (VLAN 1 cannot be deleted).", [P("vlan", "VLAN id", "vlan")],
   os=lambda p: [f"no vlan {p['vlan']}"], cx=lambda p: [f"no vlan {p['vlan']}"], risky=True)
op("vlan_untagged", "VLANs", "Port as untagged (access) member", "Put ports in a VLAN as untagged (CX: access port).", [P("ports", "Ports", "ports"), P("vlan", "VLAN id", "vlan")],
   os=lambda p: [x for pt in p["ports"] for x in (f"vlan {p['vlan']}", f"untagged {pt}", "exit")],
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", ["no routing", f"vlan access {p['vlan']}"]), risky=True)
op("vlan_tagged", "VLANs", "Port as tagged (trunk) member", "Add a VLAN to a trunk port (CX: allowed VLAN on a trunk).", [P("ports", "Ports", "ports"), P("vlan", "VLAN id", "vlan")],
   os=lambda p: [x for pt in p["ports"] for x in (f"vlan {p['vlan']}", f"tagged {pt}", "exit")],
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", ["no routing", f"vlan trunk allowed {p['vlan']}"]), risky=True)
op("vlan_native", "VLANs", "Trunk native VLAN (CX)", "Set the native/untagged VLAN of a CX trunk port.", [P("ports", "Ports", "ports"), P("vlan", "VLAN id", "vlan")],
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", ["no routing", f"vlan trunk native {p['vlan']}"]), risky=True)
op("vlan_remove_port", "VLANs", "Remove ports from a VLAN", "Take ports out of a VLAN (tagged/untagged).", [P("ports", "Ports", "ports"), P("vlan", "VLAN id", "vlan"), P("kind", "Membership", "select", options=["tagged", "untagged"])],
   os=lambda p: [x for pt in p["ports"] for x in (f"vlan {p['vlan']}", f"no {p['kind']} {pt}", "exit")],
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", [f"no vlan trunk allowed {p['vlan']}" if p["kind"] == "tagged" else "no vlan access"]), risky=True)

# ---- ports ---------------------------------------------------------------
op("port_desc", "Ports", "Port description", "Name a port.", [P("ports", "Ports", "ports"), P("text", "Description", "text")],
   os=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", [f"name {q(p['text'])}"]),
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", [f"description {p['text']}"]))
op("port_state", "Ports", "Enable / disable port", "Administratively turn ports on or off.", [P("ports", "Ports", "ports"), P("state", "State", "select", options=["enable", "disable"])],
   os=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", [p["state"]]),
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", ["no shutdown" if p["state"] == "enable" else "shutdown"]), risky=True)
op("port_poe", "Ports", "PoE on a port (ArubaOS-Switch)", "Turn Power over Ethernet on or off.", [P("ports", "Ports", "ports"), P("state", "State", "select", options=["enable", "disable"])],
   os=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", [("" if p["state"] == "enable" else "no ") + "power-over-ethernet"]))

# ---- spanning tree / link aggregation -----------------------------------
op("stp_mode", "Layer 2", "Spanning tree mode", "Enable spanning tree in a mode.", [P("mode", "Mode", "select", options=["mstp", "rapid"])],
   os=lambda p: [f"spanning-tree mode {'mstp' if p['mode'] == 'mstp' else 'rapid-pvst'}", "spanning-tree"],
   cx=lambda p: [f"spanning-tree mode {'mstp' if p['mode'] == 'mstp' else 'rpvst'}", "spanning-tree"], risky=True)
op("stp_edge", "Layer 2", "Edge (portfast) port", "Mark ports that connect end devices so they forward immediately.", [P("ports", "Ports", "ports")],
   os=lambda p: [f"spanning-tree {pt} admin-edge-port" for pt in p["ports"]],
   cx=lambda p: blocks(p["ports"], lambda pt: f"interface {pt}", ["spanning-tree port-type admin-edge"]))
op("lag", "Layer 2", "LACP link aggregation", "Bundle ports into an LACP group.", [P("id", "Group number (1-144)", "int144"), P("ports", "Member ports", "ports")],
   os=lambda p: [f"trunk {','.join(p['ports'])} trk{p['id']} lacp"],
   cx=lambda p: [f"interface lag {p['id']}", "no shutdown", "no routing", "lacp mode active", "exit"] + blocks(p["ports"], lambda pt: f"interface {pt}", [f"lag {p['id']}", "no shutdown"]), risky=True)
op("dhcp_snooping", "Layer 2", "DHCP snooping on a VLAN", "Turn on DHCP snooping for a VLAN (trust uplink ports separately).", [P("vlan", "VLAN id", "vlan")],
   os=lambda p: ["dhcp-snooping", f"dhcp-snooping vlan {p['vlan']}"], cx=lambda p: ["dhcpv4-snooping", f"vlan {p['vlan']}", "dhcpv4-snooping", "exit"])

# ---- layer 3 -------------------------------------------------------------
op("svi", "Layer 3", "VLAN interface IP address", "Give a VLAN an IP address (routed interface).", [P("vlan", "VLAN id", "vlan"), P("addr", "Address / prefix, e.g. 10.0.10.1/24", "cidr")],
   os=lambda p: [f"vlan {p['vlan']}", f"ip address {p['addr']}", "exit"], cx=lambda p: [f"interface vlan {p['vlan']}", f"ip address {p['addr']}", "exit"], risky=True)
op("route", "Layer 3", "Static route", "Add or remove a static route.", [P("net", "Destination, e.g. 10.9.0.0/16", "net"), P("gw", "Next hop", "ip"), P("mode", "Action", "select", options=["add", "remove"])],
   os=lambda p: [("" if p["mode"] == "add" else "no ") + f"ip route {p['net']} {p['gw']}"], cx=lambda p: [("" if p["mode"] == "add" else "no ") + f"ip route {p['net']} {p['gw']}"], risky=True)
op("gateway", "Layer 3", "Default gateway", "Set the default route.", [P("gw", "Gateway IP", "ip")],
   os=lambda p: [f"ip default-gateway {p['gw']}"], cx=lambda p: [f"ip route 0.0.0.0/0 {p['gw']}"], risky=True)

V["int144"] = v_int(1, 144)


def dialect(drv):
    return {"aruba_os": "os", "aruba_cx": "cx", "demo": "cx"}.get(drv.key)


def describe(dev):
    drv = core.make_driver(dev)
    d = dialect(drv)
    if not d or "push" not in drv.caps():
        return {"supported": False, "driver": drv.label, "groups": []}
    groups = {}
    for k, o in OPS.items():
        if d in o["build"]:
            groups.setdefault(o["group"], []).append({"key": k, "label": o["label"], "desc": o["desc"], "risky": o["risky"], "params": o["params"]})
    return {"supported": True, "driver": drv.label, "dialect": d, "groups": [{"name": g, "ops": v} for g, v in groups.items()]}


def clean(key, params):
    o = OPS.get(key)
    if not o:
        raise ValueError("unknown operation")
    params = params if isinstance(params, dict) else {}
    out = {}
    for p in o["params"]:
        raw = params.get(p["name"], "")
        try:
            out[p["name"]] = v_sel(*p["options"])(raw) if p["type"] == "select" else V[p["type"]](raw)
        except (ValueError, TypeError) as e:
            raise ValueError(f"{p['label']}: {e}")
    if key == "vlan_delete" and out["vlan"] == "1":
        raise ValueError("VLAN 1 cannot be deleted")
    return out


def run(dev_id, key, params, dry=True, user="admin"):
    try:
        p = clean(key, params)
    except ValueError as e:
        return {"dry_run": dry, "title": "Configuration results", "results": [{"device": f"#{dev_id}", "host": "", "status": "failed", "steps": [], "lines": "", "message": str(e)}]}

    def build(drv):
        d = dialect(drv)
        fn = OPS[key]["build"].get(d)
        if not d or not fn:
            raise ValueError(f"{drv.label}: '{OPS[key]['label']}' is not available for this platform")
        return fn(p)
    return features.apply_lines(dev_id, f"aruba {key} " + " ".join(f"{k}={v}" for k, v in p.items()), build, dry, user, OPS[key]["risky"])
