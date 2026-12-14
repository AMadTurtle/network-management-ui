"""Per-device 'what can be configured here': a catalogue of features, what each driver supports, and a safe way to apply the simple ones.
Dry run is the default, real runs back the device up first and are recorded as job + event; commands are built on the server from validated values."""
import re
import time

from . import core, db
from .drivers import DriverError

HOST = re.compile(r"^[A-Za-z0-9._-]{1,253}$")
HOSTNAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,62}$")

# form features NetHub applies itself. name -> (label, description, [params], validator, can_remove)
FORM = {
    "hostname": ("Hostname", "The name the device calls itself.", [("value", "New hostname", "text")], HOSTNAME, False),
    "ntp": ("NTP server", "Time source. Add or remove one server.", [("value", "Server address or name", "text")], HOST, True),
    "syslog": ("Syslog server", "Send device logs to a collector. Add or remove one server.", [("value", "Server address or name", "text")], HOST, True),
}
# existing flows with their own dialogs: key -> (label, description, capability needed, UI action)
WIZARDS = {
    "snmp": ("SNMP", "Turn SNMP on with a community or SNMPv3 user so NetHub can monitor the device.", "snmp_setup", "snmp"),
    "lldp": ("LLDP", "Turn neighbour discovery on or off globally.", "lldp_setup", "lldp"),
    "backup": ("Config backup", "Store the running config now and diff it against earlier ones.", "backup", "backup"),
    "push": ("Push config template", "Render a template for this device and push it (dry run first).", "push", "push"),
    "vlans": ("VLANs", "Rename or sync VLAN names across devices.", "vlans", "vlans"),
    "wifi": ("WiFi (SSIDs and radios)", "Edit SSIDs, radios, channels and power.", "wifi", "wifi"),
}


def clean(key, params):
    f = FORM.get(key)
    if not f:
        raise ValueError("unknown feature")
    params = params if isinstance(params, dict) else {}
    v = str(params.get("value", "")).strip()
    if not f[3].match(v):
        raise ValueError(f"{f[0]}: value is not valid (letters, digits, dot, dash; no spaces or quotes)")
    mode = params.get("mode", "set")
    if mode not in ("set", "remove") or (mode == "remove" and not f[4]):
        raise ValueError("mode must be 'set'" + (" or 'remove'" if f[4] else ""))
    return {"value": v, "mode": mode}


def describe(dev):
    """Everything the Configure tab shows for one device."""
    drv = core.make_driver(dev)
    caps = drv.caps()
    out = {"driver": drv.label, "wizards": [], "forms": []}
    for k, (label, desc, cap, action) in WIZARDS.items():
        out["wizards"].append({"key": k, "label": label, "desc": desc, "supported": cap in caps, "action": action})
    for k, (label, desc, params, _v, can_remove) in FORM.items():
        how = drv.feature_support(k) if "push" in caps else "none"
        out["forms"].append({"key": k, "label": label, "desc": desc, "support": how, "can_remove": can_remove,
                             "params": [{"name": n, "label": l, "type": t} for n, l, t in params],
                             "note": {"builtin": "Built-in command for this platform (not yet verified on real hardware).",
                                      "override": "Uses this device's cli_feature_lines override.",
                                      "none": "No command known for this platform. Add device variable cli_feature_lines, e.g. "
                                              '{"%s": ["<command with {value}>"]}.' % k}[how]})
    return out


def apply_lines(dev_id, tag, build, dry=True, user="admin", risky=False):
    """Shared safe-apply path. `build(drv)` returns the config lines (validated, server-built). Dry run by default; a real run backs up first,
    pushes + saves, and is recorded as a job and an event."""
    dev = core.load_device(dev_id)
    res = {"device": f"#{dev_id}", "host": "", "status": "failed", "steps": [], "lines": "", "message": ""}
    if not dev:
        res["message"] = "device not found"
        return {"dry_run": dry, "results": [res], "title": "Configuration results"}
    res.update(device=dev["name"], host=dev["host"])
    lines = []
    try:
        drv = core.make_driver(dev)
        if "push" not in drv.caps():
            raise DriverError(f"{drv.label}: this driver cannot push configuration")
        lines = build(drv)
        res["lines"] = "\n".join(lines)
        if dry:
            res.update(status="dry", message="Dry run - nothing was changed." + (" Heads-up: this can cut your own connection to the switch and there is no automatic rollback." if risky else ""))
            return {"dry_run": True, "results": [res], "title": "Configuration results"}
        if "backup" in drv.caps():
            try:
                core.store_backup(dev_id, drv.get_config())
                res["steps"].append("config backed up")
            except Exception as e:
                res["steps"].append(f"WARNING: backup failed ({str(e)[:100]}), continuing")
        out = drv.push(lines, save=True)
        res["steps"].append("applied" + (f": {str(out)[:100]}" if out else ""))
        res.update(status="ok", message="Applied and config saved.")
        db.add_event(dev_id, "info", "feature", f"{dev['name']}: {tag} by {user}")
    except Exception as e:
        res["message"] = str(e)[:400]
    finally:
        if not dry and res["lines"]:
            db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                  (time.time(), dev_id, None, user, 0, "ok" if res["status"] == "ok" else "failed", res["lines"],
                   (f"{tag}\n" + "\n".join(res["steps"]) + "\n" + res["message"]).strip()))
    return {"dry_run": dry, "results": [res], "title": "Configuration results"}


def run(dev_id, key, params, dry=True, user="admin"):
    try:
        p = clean(key, params)
    except ValueError as e:
        return {"dry_run": dry, "title": "Configuration results", "results": [{"device": f"#{dev_id}", "host": "", "status": "failed", "steps": [], "lines": "", "message": str(e)}]}
    return apply_lines(dev_id, f"{key} {p['mode']} '{p['value']}'", lambda drv: drv.feature_lines(key, p["value"], p["mode"]), dry, user)
