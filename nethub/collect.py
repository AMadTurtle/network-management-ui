"""Slow-moving inventory data (VLANs, connected clients). Collected on its own schedule by the poller,
stored in the database, and merged for the UI."""
import json
import re
import time

from . import db

INTERVALS = {"vlans": 900, "clients": 300, "neighbors": 300, "guests": 300}     # seconds between collections per device
UPLINK_MACS = 24                               # a wired port that has learned >= this many MACs is treated as an uplink/trunk


def norm_mac(m):
    h = re.sub(r"[^0-9a-f]", "", (m or "").lower())
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else None


def _state(dev_id, kind, ok, error, count):
    db.ex("INSERT INTO collect_state(device_id,kind,ts,ok,error,count) VALUES(?,?,?,?,?,?) ON CONFLICT(device_id,kind) "
          "DO UPDATE SET ts=excluded.ts, ok=excluded.ok, error=excluded.error, count=excluded.count",
          (dev_id, kind, time.time(), ok, error, count))


def store_vlans(dev_id, rows):
    now = time.time()
    with db.tx() as c:
        c.execute("DELETE FROM vlans WHERE device_id=?", (dev_id,))
        c.executemany("INSERT OR REPLACE INTO vlans(device_id,vlan_id,name,tagged,untagged,updated) VALUES(?,?,?,?,?,?)",
                      [(dev_id, int(r["vlan_id"]), r.get("name", ""), json.dumps(r.get("tagged", [])),
                        json.dumps(r.get("untagged", [])), now) for r in rows])


def store_guests(dev_id, rows):
    now = time.time()
    with db.tx() as c:
        c.execute("DELETE FROM guests WHERE device_id=?", (dev_id,))
        c.executemany("INSERT OR REPLACE INTO guests(device_id,vmid,name,type,node,status,cpus,cpu_pct,mem,maxmem,disk,uptime_s,tags,nics,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      [(dev_id, g["vmid"], g["name"], g["type"], g["node"], g["status"], g["cpus"], g["cpu_pct"], g["mem"], g["maxmem"], g["disk"], g["uptime_s"],
                        g["tags"], json.dumps(g["nics"]), now) for g in rows])
    return len(rows)


def guests_list(dev_id=None):
    out = []
    for r in db.q("SELECT g.*, d.name device FROM guests g JOIN devices d ON d.id=g.device_id" + (" WHERE g.device_id=?" if dev_id else "") + " ORDER BY d.name COLLATE NOCASE, g.node, g.vmid",
                  (dev_id,) if dev_id else ()):
        out.append(dict(r, nics=json.loads(r["nics"] or "[]")))
    return out


def store_neighbors(dev_id, rows):
    now = time.time()
    with db.tx() as c:
        c.execute("DELETE FROM neighbors WHERE device_id=?", (dev_id,))
        c.executemany("INSERT INTO neighbors(device_id,port,proto,remote_name,remote_port,remote_descr,remote_chassis,updated) VALUES(?,?,?,?,?,?,?,?)",
                      [(dev_id, r["port"], r.get("proto", "lldp"), r.get("name", ""), r.get("remote_port", ""), r.get("descr", ""), r.get("chassis", ""), now) for r in rows])
    return len(rows)


def neighbors_by_port(dev_id=None):
    """{device_id: {port: [neighbour, ...]}}"""
    out = {}
    for r in db.q("SELECT * FROM neighbors" + (" WHERE device_id=?" if dev_id else "") + " ORDER BY device_id, port", (dev_id,) if dev_id else ()):
        out.setdefault(r["device_id"], {}).setdefault(r["port"], []).append(
            {"proto": r["proto"], "name": r["remote_name"], "port": r["remote_port"], "descr": r["remote_descr"], "chassis": r["remote_chassis"]})
    return out


def store_clients(dev_id, rows):
    now = time.time()
    prev = {(r["mac"], r["kind"]): r["first_seen"] for r in db.q("SELECT mac, kind, first_seen FROM clients WHERE device_id=?", (dev_id,))}
    data = {}
    for r in rows:
        mac = norm_mac(r.get("mac"))
        if not mac or mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
            continue
        k = (mac, r.get("kind", "wired"))
        data[k] = (dev_id, mac, k[1], r.get("ip") or None, r.get("hostname") or None, r.get("port"), r.get("vlan"),
                   r.get("ssid") or None, r.get("signal"), prev.get(k, now), now)
    with db.tx() as c:
        c.execute("DELETE FROM clients WHERE device_id=?", (dev_id,))
        c.executemany("INSERT INTO clients(device_id,mac,kind,ip,hostname,port,vlan,ssid,signal,first_seen,last_seen) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?)", list(data.values()))
    return len(data)


def due(dev_id, kind, now):
    r = db.one("SELECT ts FROM collect_state WHERE device_id=? AND kind=?", (dev_id, kind))
    return not r or now - (r["ts"] or 0) >= INTERVALS[kind]


def collect(dev, drv, kinds=None, force=False):
    """Run due collections for one device. Never raises; failures are recorded in collect_state."""
    now, report = time.time(), {}
    for kind in kinds or INTERVALS:
        if kind not in drv.caps() or (not force and not due(dev["id"], kind, now)):
            continue
        try:
            rows = getattr(drv, kind)()
            if rows is None:
                _state(dev["id"], kind, 0, "needs SNMP credentials on this device", 0)
                report[kind] = "needs SNMP credentials"
                continue
            n = len(rows)
            {"vlans": store_vlans, "clients": store_clients, "neighbors": store_neighbors, "guests": store_guests}[kind](dev["id"], rows)
            _state(dev["id"], kind, 1, None, n)
            report[kind] = n
        except Exception as e:
            _state(dev["id"], kind, 0, str(e)[:300], 0)
            report[kind] = f"error: {e}"
    return report


# ---- read side -------------------------------------------------------------------------------------------
def vlan_overview():
    rows = db.q("SELECT v.*, d.name device, d.site FROM vlans v JOIN devices d ON d.id=v.device_id ORDER BY v.vlan_id, d.name")
    out = {}
    for r in rows:
        v = out.setdefault(r["vlan_id"], {"vlan_id": r["vlan_id"], "names": [], "devices": []})
        if r["name"] and r["name"] not in v["names"]:
            v["names"].append(r["name"])
        v["devices"].append({"device_id": r["device_id"], "device": r["device"], "name": r["name"],
                             "tagged": json.loads(r["tagged"]), "untagged": json.loads(r["untagged"]), "updated": r["updated"]})
    res = sorted(out.values(), key=lambda v: v["vlan_id"])
    for v in res:
        v["mismatch"] = len(v["names"]) > 1
    return res


def infra_info():
    """(host_ips, auto_macs, flags): what counts as network gear. A MAC is gear when it was seen with the IP of a managed device,
    belongs to a UniFi device NetHub reads through its controller, or the user flagged it; an explicit 'not gear' flag wins."""
    devs = db.q("SELECT host, vars FROM devices")
    hosts = {d["host"] for d in devs if d["host"]}
    macs = set()
    for d in devs:
        try:
            m = norm_mac((json.loads(d["vars"] or "{}")).get("unifi_mac"))
        except (ValueError, TypeError):
            m = None
        if m:
            macs.add(m)
    for r in db.q("SELECT DISTINCT mac, ip FROM clients WHERE ip IS NOT NULL"):
        if r["ip"] in hosts:
            macs.add(r["mac"])
    return hosts, macs, {r["mac"]: bool(r["infra"]) for r in db.q("SELECT mac, infra FROM client_flags")}


def merged_clients(q="", device_id=None, vlan=None, kind="", edge_only=False, limit=1000, infra="all"):
    """One row per MAC. Location comes from the most 'edge' sighting (wireless AP, or the wired port that has
    learned the fewest MACs); IP and hostname are filled in from any source (ARP caches, DHCP, UniFi)."""
    rows = db.q("SELECT c.*, d.name device FROM clients c JOIN devices d ON d.id=c.device_id")
    per_port = {}
    for r in rows:
        if r["kind"] == "wired":
            per_port[(r["device_id"], r["port"])] = per_port.get((r["device_id"], r["port"]), 0) + 1
    by_mac = {}
    for r in rows:
        by_mac.setdefault(r["mac"], []).append(r)
    out = []
    for mac, rs in by_mac.items():
        loc = [r for r in rs if r["kind"] in ("wired", "wireless")]
        best = min(loc, key=lambda r: (0 if r["kind"] == "wireless" else 1, per_port.get((r["device_id"], r["port"]), 0))) if loc else rs[0]
        n_on_port = per_port.get((best["device_id"], best["port"]), 0) if best["kind"] == "wired" else 0
        pick = lambda f: next((r[f] for r in sorted(rs, key=lambda r: r is not best) if r[f]), None)
        out.append({"mac": mac, "ip": pick("ip"), "hostname": pick("hostname"), "device_id": best["device_id"],
                    "device": best["device"], "port": best["port"], "vlan": pick("vlan"), "kind": best["kind"] if loc else "arp",
                    "ssid": best["ssid"], "signal": best["signal"], "uplink": n_on_port >= UPLINK_MACS, "macs_on_port": n_on_port,
                    "first_seen": min(r["first_seen"] for r in rs), "last_seen": max(r["last_seen"] for r in rs),
                    "seen_on": sorted({r["device"] for r in rs if r["device_id"] != best["device_id"]})})
    hosts, auto, flags = infra_info()
    for c in out:
        c["infra"] = flags[c["mac"]] if c["mac"] in flags else (c["mac"] in auto or c["ip"] in hosts)
        c["flagged"] = c["mac"] in flags
    hidden = sum(1 for c in out if c["infra"]) if infra == "hide" else 0
    if infra == "hide":
        out = [c for c in out if not c["infra"]]
    elif infra == "only":
        out = [c for c in out if c["infra"]]
    ql = q.lower().strip()
    def keep(c):
        if device_id and c["device_id"] != device_id: return False
        if vlan and c["vlan"] != vlan: return False
        if kind and c["kind"] != kind: return False
        if edge_only and c["uplink"]: return False
        return not ql or any(ql in str(c[k] or "").lower() for k in ("mac", "ip", "hostname", "device", "port", "ssid"))
    out = [c for c in out if keep(c)]
    out.sort(key=lambda c: (c["device"] or "", c["port"] or "", c["mac"]))
    return {"total": len(out), "items": out[:limit], "hidden_infra": hidden,
            "kinds": {k: sum(1 for c in out if c["kind"] == k) for k in ("wired", "wireless", "arp")}}
