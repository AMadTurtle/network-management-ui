"""Adopt devices: log in over SSH, enable SNMP, verify it answers, then store a credential and start monitoring."""
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import core, crypto, db, drivers, snmp

SAFE = re.compile(r"^[A-Za-z0-9_.@:+=-]{3,64}$")        # community / passwords: nothing a CLI could misread
USER = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
TEXT = re.compile(r"^[A-Za-z0-9 _.,@/#()+:-]{0,80}$")    # location / contact: no quotes, $, `, newlines
HOST = re.compile(r"^[A-Za-z0-9._-]{1,253}$")
MASK = "********"


class SpecError(ValueError):
    pass


def build_spec(d):
    """Validate user input (it ends up inside device CLI commands, so be strict). -> (spec, generated_community?)"""
    v = "3" if str(d.get("version", "2c")) == "3" else "2c"
    spec = {"version": v, "location": (d.get("location") or "").strip(), "contact": (d.get("contact") or "").strip()}
    for k in ("location", "contact"):
        if not TEXT.match(spec[k]):
            raise SpecError(f"{k}: only letters, digits, spaces and . , @ / # ( ) + : - are allowed (max 80 characters)")
    generated = False
    if v == "2c":
        c = (d.get("community") or "").strip()
        if not c:
            c, generated = secrets.token_hex(8), True
        if not SAFE.match(c):
            raise SpecError("community: 3-64 characters from letters, digits and _ . @ : + = -")
        spec["community"] = c
    else:
        spec["user"] = (d.get("snmp_user") or "").strip()
        if not USER.match(spec["user"]):
            raise SpecError("SNMPv3 user: 1-32 letters, digits, _ or -")
        for k, src in (("auth_pass", "snmp_auth_pass"), ("priv_pass", "snmp_priv_pass")):
            p = (d.get(src) or "").strip()
            if (k == "auth_pass" or p) and not (SAFE.match(p) and len(p) >= 8):
                raise SpecError(f"{src}: at least 8 characters from letters, digits and _ . @ : + = -")
            spec[k] = p
    return spec, generated


def masked(spec):
    return {k: (MASK if k in ("community", "auth_pass", "priv_pass") and v else v) for k, v in spec.items()}


def snmp_cred_fields(ssh_data, spec):
    """The login credential plus the SNMP settings: what the poller needs from now on."""
    data = {k: v for k, v in ssh_data.items() if k not in ("community", "snmp_user", "snmp_auth_pass", "snmp_priv_pass", "snmp_version", "snmp_level")}
    if spec["version"] == "2c":
        data.update(community=spec["community"], snmp_version="2c")
    else:
        data.update(snmp_version="3", snmp_user=spec["user"], snmp_auth_pass=spec["auth_pass"])
        if spec.get("priv_pass"):
            data["snmp_priv_pass"] = spec["priv_pass"]
    return data


def run(targets, spec, ssh_cred_id=None, new_cred_name="", dry=True, user="admin", settings=None):
    settings = settings or db.get_settings()
    ssh_name = (db.one("SELECT name FROM credentials WHERE id=?", (ssh_cred_id,)) or {}).get("name") if ssh_cred_id else None
    lock = threading.Lock()
    state = {"cred_id": None}

    def new_cred(cred_data):
        """Create the combined login+SNMP credential once, on the first verified success."""
        with lock:
            if state["cred_id"] is None:
                base = (new_cred_name or f"{ssh_name or 'login'} + SNMP v{spec['version']}").strip()[:80]
                name = base if not db.one("SELECT 1 x FROM credentials WHERE name=?", (base,)) else f"{base} {time.strftime('%Y%m%d-%H%M%S')}"
                state["cred_id"] = db.ex("INSERT INTO credentials(name,data_enc) VALUES(?,?)", (name, crypto.enc(cred_data)))
            return state["cred_id"]

    def one(t):
        steps = []
        res = {"device": t.get("name") or t.get("host") or f"#{t.get('device_id')}", "host": t.get("host"), "status": "failed",
               "steps": steps, "lines": "", "message": ""}
        try:
            dev = _resolve(t, ssh_cred_id)
            res.update(device=dev["name"], host=dev["host"])
            login = crypto.dec((db.one("SELECT data_enc FROM credentials WHERE id=?", (ssh_cred_id or dev.get("cred_id") or 0,)) or {}).get("data_enc"))
            if not login.get("username"):
                raise drivers.DriverError("no SSH login: pick a credential with a username and password")
            drv = drivers.get(dev["driver"])(dev, login, settings)
            res["lines"] = "\n".join(drv.snmp_plan(masked(spec)))          # also proves the platform supports it
            if dry:
                res.update(status="dry", message="Dry run - nothing was changed on the device.")
                return res
            dev = _persist_new(dev, t, ssh_cred_id, drv)
            drv.dev = dev
            if "backup" in drv.caps():
                try:
                    core.store_backup(dev["id"], drv.get_config())
                    steps.append("config backed up")
                except Exception as e:
                    steps.append(f"WARNING: backup failed ({str(e)[:120]}), continuing - the change only adds SNMP lines")
            out = drv.snmp_apply(spec, save=True)
            steps.append("SNMP configured on the device" + (f": {out[:120]}" if out else ""))
            new = snmp_cred_fields(login, spec)
            err = None
            for attempt in range(4):                                          # agents need a moment to start
                try:
                    ident = snmp.identity(new, dev["host"], settings.get("snmp_timeout", 3))
                    break
                except Exception as e:
                    ident, err = None, e
                    time.sleep(2)
            if ident is None:
                res.update(status="unverified", message=f"SNMP was configured but the device does not answer SNMP yet ({err}). Check that "
                           "the NetHub server is allowed to reach UDP 161 (ACLs, management VRF/interface, firewall). The credential was NOT saved.")
                db.add_event(dev["id"], "warning", "snmp_unverified", f"{dev['name']}: SNMP configured but not answering")
                return res
            cid = new_cred(new)
            db.ex("UPDATE devices SET cred_id=? WHERE id=?", (cid, dev["id"]))
            db.ex("INSERT INTO snmp_state(device_id,ts,ok,sysname,location,contact,descr,error) VALUES(?,?,1,?,?,?,?,NULL) ON CONFLICT(device_id) DO UPDATE "
                  "SET ts=excluded.ts, ok=1, sysname=excluded.sysname, location=excluded.location, contact=excluded.contact, descr=excluded.descr, error=NULL",
                  (dev["id"], time.time(), ident.get("sysname"), ident.get("location"), ident.get("contact"), (ident.get("sysdescr") or "")[:300]))
            steps.append("SNMP verified and credential assigned")
            db.add_event(dev["id"], "info", "snmp_enabled", f"{dev['name']}: SNMP v{spec['version']} enabled and adopted by {user}")
            res.update(status="ok", message="Adopted. Monitoring over SNMP starts on the next poll.")
        except Exception as e:
            res["message"] = str(e)
        finally:
            if res["status"] != "dry" and res.get("host") and (db.one("SELECT id FROM devices WHERE host=?", (res["host"],))):
                d = db.one("SELECT id FROM devices WHERE host=?", (res["host"],))
                db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                      (time.time(), d["id"], None, user, 0, "ok" if res["status"] == "ok" else "failed", res["lines"],
                       ("adopt / enable SNMP\n" + "\n".join(steps) + "\n" + res["message"]).strip()))
        return res

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(targets)))) as ex:
        results = list(ex.map(one, targets))
    return {"dry_run": dry, "results": results, "credential_id": state["cred_id"]}


def _resolve(t, ssh_cred_id):
    if t.get("device_id"):
        dev = core.load_device(int(t["device_id"]))
        if not dev:
            raise drivers.DriverError("device not found")
        return dev
    host = (t.get("host") or "").strip()
    if not HOST.match(host):
        raise drivers.DriverError("invalid host")
    row = db.one("SELECT id FROM devices WHERE host=?", (host,))
    if row:
        return core.load_device(row["id"])
    return {"id": 0, "name": (t.get("name") or host)[:80], "host": host, "driver": t.get("driver") or "generic", "vars": {}, "cred_id": ssh_cred_id,
            "group_id": None, "site": "", "vendor": ""}


def _persist_new(dev, t, ssh_cred_id, drv):
    """Brand-new hosts (from discovery) are inserted when the real run starts."""
    if dev["id"]:
        return dev
    vendor = drivers.get(dev["driver"]).vendor
    name = dev["name"] if not db.one("SELECT 1 x FROM devices WHERE name=?", (dev["name"],)) else dev["host"]
    did = db.ex("INSERT INTO devices(name,host,vendor,driver,cred_id,created) VALUES(?,?,?,?,?,?)",
                (name, dev["host"], vendor if vendor != "Generic" else "", dev["driver"], ssh_cred_id, time.time()))
    return core.load_device(did)
