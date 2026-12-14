"""WiFi management across UniFi controllers and OpenWrt access points. Dry run is the default; a real run backs the
device up first, never stores or logs a passphrase, and only changes the fields that were provided."""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import core, db, drivers, vlansync

SSID_RE = re.compile(r"^[A-Za-z0-9 _.,:;!#%&()*+/=?@^~<>\[\]{}|-]{1,32}$")      # no quotes, backslash, $, backtick
PASS_RE = re.compile(r"^[A-Za-z0-9 _.,:;!#%&()*+/=?@^~<>\[\]{}|-]{8,63}$")
NET_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
SECURITY = ("open", "wpa2", "wpa3", "wpa2/wpa3")
WIDTHS = ("20", "40", "80", "160")


class SpecError(ValueError):
    pass


def build_ssid_spec(d):
    spec = {}
    name = str(d.get("name") or "").strip()
    if not SSID_RE.match(name):
        raise SpecError("SSID: 1-32 characters; letters, digits, spaces and . , : ; ! # % & ( ) * + / = ? @ ^ ~ < > [ ] { } | _ - only "
                        "(no quotes, backslash, $ or backtick)")
    spec["name"] = name
    match = str(d.get("match") or "").strip()
    if match:
        if not SSID_RE.match(match):
            raise SpecError("invalid existing SSID name")
        spec["match"] = match
    if d.get("security") not in (None, ""):
        if d["security"] not in SECURITY:
            raise SpecError("security must be one of " + ", ".join(SECURITY))
        spec["security"] = d["security"]
    pw = d.get("passphrase")
    if pw not in (None, ""):
        if not PASS_RE.match(str(pw)):
            raise SpecError("passphrase: 8-63 characters, letters/digits/common punctuation (no quotes, backslash, $ or backtick)")
        spec["passphrase"] = str(pw)
    if d.get("vlan") not in (None, ""):
        try:
            v = int(d["vlan"])
        except (TypeError, ValueError):
            raise SpecError("VLAN must be a number")
        if not 1 <= v <= 4094:
            raise SpecError("VLAN must be 1-4094")
        spec["vlan"] = v
    if d.get("network") not in (None, ""):
        if not NET_RE.match(str(d["network"])):
            raise SpecError("OpenWrt network: letters, digits and _ only (max 15)")
        spec["network"] = str(d["network"])
    for k in ("hidden", "enabled"):
        if d.get(k) is not None:
            spec[k] = bool(d[k])
    if d.get("bands") not in (None, "", "both"):
        if d["bands"] not in ("2g", "5g"):
            raise SpecError("bands must be both, 2g or 5g")
        spec["bands"] = d["bands"]
    return spec


def build_radio_spec(d):
    rid = str(d.get("radio_id") or "")
    if not re.match(r"^[A-Za-z0-9_:|.-]{1,64}$", rid):
        raise SpecError("invalid radio")
    spec = {"radio_id": rid}
    if d.get("channel") not in (None, ""):
        ch = str(d["channel"]).lower()
        if ch != "auto" and not (ch.isdigit() and 1 <= int(ch) <= 233):
            raise SpecError("channel must be 'auto' or a channel number")
        spec["channel"] = ch
    if d.get("width") not in (None, ""):
        if str(d["width"]) not in WIDTHS:
            raise SpecError("channel width must be one of " + ", ".join(WIDTHS))
        spec["width"] = str(d["width"])
    if d.get("txpower") not in (None, ""):
        tp = str(d["txpower"]).lower()
        if tp != "auto" and not (tp.isdigit() and 1 <= int(tp) <= 30):
            raise SpecError("transmit power must be 'auto' or 1-30 (dBm)")
        spec["txpower"] = tp
    if len(spec) == 1:
        raise SpecError("nothing to change")
    return spec


def _wifi_devices():
    out = []
    for r in db.q("SELECT id FROM devices WHERE enabled=1 ORDER BY name"):
        dev = core.load_device(r["id"])
        try:
            if "wifi" in core.make_driver(dev).caps():
                out.append(dev)
        except Exception:
            pass
    return out


def overview():
    """Live read of every WiFi-capable device: {ssids, radios, errors, devices}."""
    devs = _wifi_devices()

    def one(dev):
        try:
            w = core.make_driver(dev).wifi()
            return dev, w, None
        except Exception as e:
            return dev, None, str(e)[:300]
    ssids, radios, errors = [], [], []
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(devs)))) as ex:
        for dev, w, e in ex.map(one, devs):
            if e:
                errors.append({"device_id": dev["id"], "device": dev["name"], "error": e})
                continue
            ssids += [dict(s, device_id=dev["id"], device=dev["name"], platform=dev["driver"]) for s in w["ssids"]]
            radios += [dict(r, device_id=dev["id"], device=dev["name"], platform=dev["driver"]) for r in w["radios"]]
    return {"ssids": ssids, "radios": radios, "errors": errors,
            "devices": [{"id": d["id"], "name": d["name"], "driver": d["driver"]} for d in devs]}


def _targets(ids):
    seen, out = set(), []
    for i in ids:
        dev = core.load_device(int(i))
        if not dev:
            continue
        dev = vlansync._target(dev)          # UniFi APs/switches are managed through their controller
        if dev["id"] not in seen:
            seen.add(dev["id"])
            out.append(dev)
    return out


def _run(dev_ids, dry, user, what, plan_fn, apply_fn, label):
    def one(dev):
        res = {"device": dev["name"], "host": dev["host"], "status": "failed", "steps": [], "lines": "", "message": ""}
        try:
            drv = core.make_driver(dev)
            if "wifi" not in drv.caps():
                res.update(status="skipped", message="this device type has no WiFi management")
                return res
            res["lines"] = "\n".join(plan_fn(drv))
            if dry:
                res.update(status="dry", message="Dry run - nothing was changed. WiFi clients on the affected radios reconnect briefly after a real run.")
                return res
            if "backup" in drv.caps():
                try:
                    core.store_backup(dev["id"], drv.get_config())
                    res["steps"].append("config backed up")
                except Exception as e:
                    res["steps"].append(f"WARNING: backup failed ({str(e)[:100]}), continuing")
            out = apply_fn(drv)
            res["steps"].append(str(out)[:200])
            res.update(status="ok", message="Applied.")
            db.add_event(dev["id"], "info", "wifi_changed", f"{dev['name']}: {label} by {user}")
        except Exception as e:
            res["message"] = str(e)[:400]
        finally:
            if not dry and res["status"] != "skipped":
                db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                      (time.time(), dev["id"], None, user, 0, "ok" if res["status"] == "ok" else "failed", res["lines"],
                       (what + "\n" + "\n".join(res["steps"]) + "\n" + res["message"]).strip()))
        return res
    devs = _targets(dev_ids)
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(devs)))) as ex:
        return {"dry_run": dry, "results": list(ex.map(one, devs)), "title": what}


def _masked(spec):
    return dict(spec, passphrase="********") if spec.get("passphrase") else spec


def apply_ssid(dev_ids, spec, dry, user):
    """Create or update one SSID on every target. The driver sees the masked spec for previews, the real one to apply."""
    return _run(dev_ids, dry, user, "WiFi SSID change", lambda drv: drv.wifi_plan_ssid(_masked(spec)),
                lambda drv: drv.wifi_set_ssid(spec), f"SSID {spec['name']!r}")


def apply_radio(dev_id, spec, dry, user):
    return _run([dev_id], dry, user, "WiFi radio change", lambda drv: drv.wifi_plan_radio(spec),
                lambda drv: drv.wifi_set_radio(spec), f"radio {spec['radio_id']}")
