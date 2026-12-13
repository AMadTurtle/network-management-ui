"""Poller. Run several processes with --shard i/n to scale horizontally (devices are split by id % n)."""
import argparse
import logging
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import collect, core, db, drivers

log = logging.getLogger("nethub.poller")


def poll_device(dev_id):
    dev = core.load_device(dev_id)
    if not dev or not dev["enabled"]:
        return
    st = db.get_settings()
    now = time.time()
    try:
        drv = core.make_driver(dev, st)
    except Exception as e:
        db.ex("UPDATE devices SET last_error=?, last_poll=? WHERE id=?", (str(e)[:300], now, dev_id))
        return
    up, ms = core.reachable(dev, drv)
    name = dev["name"]
    if not up:
        fc = (dev["fail_count"] or 0) + 1
        status = "down" if fc >= st["down_after"] else dev["status"]
        db.ex("UPDATE devices SET fail_count=?, status=?, last_poll=?, latency_ms=NULL WHERE id=?",
              (fc, status, now, dev_id))
        if status == "down" and dev["status"] != "down":
            db.add_event(dev_id, "critical", "device_down", f"{name} ({dev['host']}) is unreachable")
        return
    if dev["status"] == "down":
        db.add_event(dev_id, "info", "device_up", f"{name} is reachable again")
    upd = {"status": "up", "fail_count": 0, "last_seen": now, "last_poll": now, "latency_ms": ms,
           "last_error": None}
    err_msgs = []
    try:
        ident = drv.identify()
        if "sysname" in ident:                 # only SNMP identities carry this: remember it for the SNMP page
            db.ex("INSERT INTO snmp_state(device_id,ts,ok,sysname,location,contact,descr,error) VALUES(?,?,1,?,?,?,?,NULL) "
                  "ON CONFLICT(device_id) DO UPDATE SET ts=excluded.ts, ok=1, sysname=excluded.sysname, location=excluded.location, "
                  "contact=excluded.contact, descr=excluded.descr, error=NULL",
                  (dev_id, now, ident.get("sysname"), ident.get("location"), ident.get("contact"), (ident.get("sysdescr") or "")[:300]))
        for k in ("sysdescr", "firmware", "model", "uptime_s"):
            if ident.get(k) not in (None, ""):
                upd[k] = ident[k]
        if ident.get("uptime_s") is not None and dev["uptime_s"] and ident["uptime_s"] + 30 < dev["uptime_s"]:
            db.add_event(dev_id, "warning", "reboot", f"{name} rebooted (uptime reset)", dedup=f"reboot:{dev_id}")
    except Exception as e:
        err_msgs.append(f"identify: {e}")
        if drv.has_snmp():
            db.ex("INSERT INTO snmp_state(device_id,ts,ok,error) VALUES(?,?,0,?) ON CONFLICT(device_id) DO UPDATE SET "
                  "ts=excluded.ts, ok=0, error=excluded.error", (dev_id, now, str(e)[:300]))
    metrics = [("latency_ms", ms)] if ms is not None else []
    if "interfaces" in drv.caps():
        try:
            tot_in, tot_out, tot_err = process_interfaces(dev, drv.interfaces(), now, st)
            upd.update(in_bps=tot_in, out_bps=tot_out, err_delta=tot_err)
            metrics += [("in_bps", tot_in), ("out_bps", tot_out), ("errors", tot_err)]
        except Exception as e:
            err_msgs.append(f"interfaces: {e}")
    try:
        for key, ok, msg in drv.extra_checks():
            if not ok:
                db.add_event(dev_id, "warning", "check_failed", msg, dedup=f"{key}:{dev_id}")
    except Exception as e:
        err_msgs.append(f"checks: {e}")
    if err_msgs:
        upd["last_error"] = "; ".join(err_msgs)[:400]
        db.add_event(dev_id, "warning", "poll_error", f"{name}: {upd['last_error']}",
                     dedup=f"poll_error:{dev_id}")
    cols = ", ".join(f"{k}=?" for k in upd)
    with db.tx() as c:
        c.execute(f"UPDATE devices SET {cols} WHERE id=?", (*upd.values(), dev_id))
        c.executemany("INSERT INTO metrics(ts,device_id,key,value) VALUES(?,?,?,?)",
                      [(now, dev_id, k, v) for k, v in metrics])
    try:
        collect.collect(dev, drv)               # VLANs / clients, each on its own slower schedule
    except Exception as e:
        log.warning("collect %s failed: %s", name, e)
    hrs = st["backup_interval_hours"]
    if hrs and "backup" in drv.caps() and (now - (dev["last_backup"] or 0)) > hrs * 3600:
        try:
            core.store_backup(dev_id, drv.get_config())
        except Exception as e:
            db.add_event(dev_id, "warning", "backup_failed", f"{name}: backup failed: {e}",
                         dedup=f"backup:{dev_id}", cooldown=6 * 3600)
            db.ex("UPDATE devices SET last_backup=? WHERE id=?", (now - hrs * 3600 + 3600, dev_id))


def process_interfaces(dev, rows, now, st):
    dev_id = dev["id"]
    prev = {r["ifindex"]: r for r in db.q("SELECT * FROM interfaces WHERE device_id=?", (dev_id,))}
    tot_in = tot_out = tot_err = 0
    out = []
    for r in rows:
        p = prev.get(r["ifindex"])
        in_bps = out_bps = 0.0
        derr = 0
        if p and p["updated"] and now > p["updated"]:
            dt = now - p["updated"]
            d = lambda a, b: a - b if a >= b else 0           # counter reset / wrap => skip sample
            in_bps = d(r["in_octets"], p["in_octets"] or 0) * 8 / dt
            out_bps = d(r["out_octets"], p["out_octets"] or 0) * 8 / dt
            derr = d(r["in_errors"], p["in_errors"] or 0) + d(r["out_errors"], p["out_errors"] or 0)
            if r["oper"] != p["oper"] and r["admin"] == 1:
                state = "up" if r["oper"] == 1 else "down"
                db.add_event(dev_id, "warning" if state == "down" else "info", "link_" + state,
                             f"{dev['name']} {r['name']} link {state}", dedup=f"link:{dev_id}:{r['ifindex']}:{state}",
                             cooldown=120)
            if derr >= st["err_threshold"]:
                db.add_event(dev_id, "warning", "if_errors",
                             f"{dev['name']} {r['name']}: {derr} new errors (in {r['in_errors']}, out {r['out_errors']} total)",
                             dedup=f"errs:{dev_id}:{r['ifindex']}")
        tot_in += in_bps if r["oper"] == 1 else 0
        tot_out += out_bps if r["oper"] == 1 else 0
        tot_err += derr
        out.append((dev_id, r["ifindex"], r["name"], r.get("alias", ""), r["admin"], r["oper"], r["speed_mbps"],
                    r["in_octets"], r["out_octets"], r["in_errors"], r["out_errors"], r["in_discards"],
                    r["out_discards"], in_bps, out_bps, derr, r["in_errors"] + r["out_errors"], now))
    with db.tx() as c:
        c.executemany("""INSERT INTO interfaces(device_id,ifindex,name,alias,admin,oper,speed_mbps,in_octets,
            out_octets,in_errors,out_errors,in_discards,out_discards,in_bps,out_bps,err_delta,err_total,updated)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(device_id,ifindex) DO UPDATE SET
            name=excluded.name,alias=excluded.alias,admin=excluded.admin,oper=excluded.oper,
            speed_mbps=excluded.speed_mbps,in_octets=excluded.in_octets,out_octets=excluded.out_octets,
            in_errors=excluded.in_errors,out_errors=excluded.out_errors,in_discards=excluded.in_discards,
            out_discards=excluded.out_discards,in_bps=excluded.in_bps,out_bps=excluded.out_bps,
            err_delta=excluded.err_delta,err_total=excluded.err_total,updated=excluded.updated""", out)
        seen = [r["ifindex"] for r in rows]
        if seen:
            c.execute(f"DELETE FROM interfaces WHERE device_id=? AND ifindex NOT IN ({','.join('?' * len(seen))})",
                      (dev_id, *seen))
    return tot_in, tot_out, tot_err


def purge():
    st = db.get_settings()
    now = time.time()
    db.ex("DELETE FROM metrics WHERE ts<?", (now - st["metric_retention_days"] * 86400,))
    db.ex("DELETE FROM events WHERE ts<?", (now - st["event_retention_days"] * 86400,))
    db.ex("DELETE FROM backups WHERE id NOT IN (SELECT id FROM backups b2 WHERE b2.device_id=backups.device_id "
          "ORDER BY ts DESC, id DESC LIMIT 50)")


def run(shard=(0, 1), once=False):
    db.init()
    drivers.load_all()
    stop = threading.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stop.set())
    st = db.get_settings()
    pool = ThreadPoolExecutor(max_workers=st["workers"], thread_name_prefix="poll")
    nxt, inflight, last_purge = {}, set(), 0
    log.info("poller started shard=%d/%d workers=%d", shard[0], shard[1], st["workers"])
    while not stop.is_set():
        st = db.get_settings()
        now = time.time()
        ids = [r for r in db.q("SELECT id, poll_interval FROM devices WHERE enabled=1 AND id % ? = ?",
                               (shard[1], shard[0]))]
        for r in ids:
            i = r["id"]
            if i in inflight or nxt.get(i, 0) > now:
                continue
            nxt[i] = now + (r["poll_interval"] or st["poll_interval"])
            inflight.add(i)
            f = pool.submit(poll_device, i)
            f.add_done_callback(lambda fut, i=i: (inflight.discard(i), fut.exception() and
                                                  log.error("poll %s failed: %s", i, fut.exception())))
        if now - last_purge > 3600:
            purge()
            last_purge = now
        if once:
            pool.shutdown(wait=True)
            return
        stop.wait(2)
    pool.shutdown(wait=False, cancel_futures=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", default="0/1", help="i/n: handle devices with id %% n == i")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    i, n = (int(x) for x in a.shard.split("/"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    run((i, n), a.once)


if __name__ == "__main__":
    main()
