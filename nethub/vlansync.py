"""Make a VLAN carry the same name on every device. Dry run by default; real runs back the device up first."""
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import collect, core, db, drivers

NAME_CLI = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")                 # switch CLIs split on spaces
NAME_ANY = re.compile(r"^[A-Za-z0-9 _.,()+-]{1,32}$")
RESERVED = {1, 1002, 1003, 1004, 1005}                           # default VLAN and the legacy FDDI/Token Ring ids


def _target(dev):
    """UniFi devices get their VLAN names from the controller: rename it there, once."""
    if dev["driver"] == "unifi_device":
        cid = str((dev.get("vars") or {}).get("controller") or "")
        c = core.load_device(int(cid)) if cid.isdigit() else None
        if c:
            return c
    return dev


def _proposal(names):
    c = Counter(n for n in names if n)
    if not c:
        return ""
    top = max(c.values())
    best = sorted(n for n, k in c.items() if k == top)
    return next((n for n in best if NAME_CLI.match(n)), best[0])


def plan(overrides=None, only=None):
    """[{vlan_id, proposed, options, changes:[{device_id, device, from, to, lines, supported, reason}]}] for VLANs
    whose name differs between devices (or just the ids in `only`)."""
    overrides = {int(k): v for k, v in (overrides or {}).items()}
    out = []
    for v in collect.vlan_overview():
        vid = v["vlan_id"]
        if vid in RESERVED or (only is not None and vid not in only):
            continue
        eff = {}                                   # effective target id -> (device row, its current name)
        for d in v["devices"]:
            dev = core.load_device(d["device_id"])
            if not dev:
                continue
            t = _target(dev)
            if t["id"] not in eff or t["id"] == dev["id"]:
                eff[t["id"]] = (t, d["name"] or "")
        names = [n for _, n in eff.values()]
        if len(set(names)) < 2 and only is None:
            continue
        to = overrides.get(vid) or _proposal(names)
        item = {"vlan_id": vid, "proposed": to, "options": sorted({n for n in names if n}), "changes": []}
        for t, cur in sorted(eff.values(), key=lambda x: x[0]["name"]):
            if cur == to:
                continue
            ch = {"device_id": t["id"], "device": t["name"], "from": cur, "to": to, "lines": [], "supported": True, "reason": ""}
            try:
                drv = core.make_driver(t)
                cli = hasattr(drv, "vlan_rename_style")
                if not (NAME_CLI if cli else NAME_ANY).match(to or ""):
                    raise drivers.DriverError("the name has characters this device cannot take (letters, digits, _ . - only, max 32)"
                                              if cli else "invalid VLAN name")
                ch["lines"] = drv.vlan_rename_lines(vid, to)
                if not (drv.caps() & {"push", "inventory"}) and not cli:
                    raise drivers.DriverError("no write access on this device type")
            except Exception as e:
                ch.update(supported=False, reason=str(e)[:200])
            item["changes"].append(ch)
        if item["changes"]:
            out.append(item)
    return out


def run(overrides, only, dry, user):
    items = plan(overrides, only)
    by_dev = {}
    for it in items:
        for ch in it["changes"]:
            by_dev.setdefault(ch["device_id"], []).append((it["vlan_id"], ch))

    def one(dev_id):
        dev = core.load_device(dev_id)
        res = []
        backed = False
        for vid, ch in by_dev[dev_id]:
            r = {"device": f"{ch['device']} - VLAN {vid}", "host": dev["host"], "status": "failed",
                 "steps": [], "lines": "\n".join(ch["lines"]), "message": ""}
            res.append(r)
            if not ch["supported"]:
                r.update(status="skipped", message=ch["reason"])
                continue
            if dry:
                r.update(status="dry", message=f"Would rename {ch['from'] or '(unnamed)'} -> {ch['to']}.")
                continue
            try:
                drv = core.make_driver(dev)
                if not backed and "backup" in drv.caps():
                    backed = True
                    try:
                        core.store_backup(dev_id, drv.get_config())
                        r["steps"].append("config backed up")
                    except Exception as e:
                        r["steps"].append(f"WARNING: backup failed ({str(e)[:100]}), continuing")
                out = drv.vlan_rename(vid, ch["to"])
                r["steps"].append("renamed" + (f": {str(out)[:100]}" if out and drv.dev["driver"] == "ubiquiti_unifi" else ""))
                ids = [dev_id] + [x["id"] for x in db.q("SELECT id FROM devices WHERE driver='unifi_device'")
                                  if (core.load_device(x["id"])["vars"] or {}).get("controller") == dev_id] if dev["driver"] == "ubiquiti_unifi" else [dev_id]
                for i in ids:
                    db.ex("UPDATE vlans SET name=? WHERE device_id=? AND vlan_id=?", (ch["to"], i, vid))
                r.update(status="ok", message=f"VLAN {vid} is now named {ch['to']}.")
                db.add_event(dev_id, "info", "vlan_renamed", f"{ch['device']}: VLAN {vid} renamed {ch['from'] or '(unnamed)'} -> {ch['to']} by {user}")
            except Exception as e:
                r["message"] = str(e)[:400]
            finally:
                if not dry and r["status"] != "skipped":
                    db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                          (time.time(), dev_id, None, user, 0, "ok" if r["status"] == "ok" else "failed", r["lines"],
                           ("rename VLAN names\n" + "\n".join(r["steps"]) + "\n" + r["message"]).strip()))
        return res

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(by_dev)))) as ex:
        results = [x for part in ex.map(one, list(by_dev)) for x in part]
    return {"dry_run": dry, "results": results, "title": "VLAN name sync"}
