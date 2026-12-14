"""Push LLDP on/off to devices. Dry run by default; real runs back the device up first and are logged as jobs + events."""
import time
from concurrent.futures import ThreadPoolExecutor

from . import core, db


def run(device_ids, enable=True, dry=True, user="admin"):
    verb = "enable" if enable else "disable"

    def one(i):
        dev = core.load_device(i)
        res = {"device": f"#{i}", "host": "", "status": "failed", "steps": [], "lines": "", "message": ""}
        if not dev:
            res["message"] = "device not found"
            return res
        res.update(device=dev["name"], host=dev["host"])
        try:
            drv = core.make_driver(dev)
            if "lldp_setup" not in drv.caps():
                res.update(status="skipped", message=f"{drv.label}: pushing LLDP settings is not supported")
                return res
            res["lines"] = "\n".join(drv.lldp_plan(enable))             # also proves the platform supports it
            if dry:
                res.update(status="dry", message=f"Would {verb} LLDP. Dry run - nothing was changed.")
                return res
            if "backup" in drv.caps():
                try:
                    core.store_backup(i, drv.get_config())
                    res["steps"].append("config backed up")
                except Exception as e:
                    res["steps"].append(f"WARNING: backup failed ({str(e)[:100]}), continuing")
            out = drv.lldp_apply(enable, save=True)
            res["steps"].append("LLDP %sd" % verb + (f": {str(out)[:100]}" if out else ""))
            res.update(status="ok", message=f"LLDP {verb}d and config saved. Neighbors appear after the next collection (~5 min).")
            db.add_event(i, "info", "lldp_push", f"{dev['name']}: LLDP {verb}d by {user}")
        except Exception as e:
            res["message"] = str(e)[:400]
        finally:
            if not dry and res["status"] not in ("skipped",):
                db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                      (time.time(), i, None, user, 0, "ok" if res["status"] == "ok" else "failed", res["lines"],
                       (f"{verb} LLDP\n" + "\n".join(res["steps"]) + "\n" + res["message"]).strip()))
        return res

    ids = list(dict.fromkeys(device_ids))
    with ThreadPoolExecutor(max_workers=min(6, max(1, len(ids)))) as ex:
        results = list(ex.map(one, ids))
    return {"dry_run": dry, "results": results, "title": f"LLDP {verb} results"}
