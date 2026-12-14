"""Find configuration and live-traffic problems that throttle the network, and turn some of them into config fixes.

Two inputs: the live interface table (speed, utilisation, errors, LLDP neighbours) and the latest stored config backup of each device.
Fixes are generated here, on the server, from what was found - the API never accepts command text from the client. Only platforms
whose CLI syntax is known (Cisco IOS style) get a fix; everything else is reported as advice. Real runs back the device up first."""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from . import collect, core, db

NAME = re.compile(r"^[A-Za-z][A-Za-z0-9/.:_-]{0,40}$")         # interface names come out of a device config: validate before reuse
VLAN = re.compile(r"^\d{1,4}$")
FIXABLE_DRIVERS = {"cisco_ios", "demo"}                          # CLI syntax known and tested for these
SEV = {"critical": 0, "warning": 1, "info": 2}


def interface_blocks(cfg):
    """{name: [indented lines]} for 'interface X' blocks of an IOS-style config."""
    out, cur = {}, None
    for line in cfg.splitlines():
        m = re.match(r"^interface\s+(\S+)", line)
        if m:
            cur = out.setdefault(m.group(1), [])
        elif cur is not None and line[:1] in (" ", "\t"):
            cur.append(line.strip())
        elif line.strip() and not line.startswith("!"):
            cur = None
    return out


def _f(dev, rule, sev, title, detail, port="", fix=None, disruptive=False, key=""):
    fixable = bool(fix) and dev["driver"] in FIXABLE_DRIVERS
    return {"id": f"{dev['id']}:{rule}:{port or key}", "device_id": dev["id"], "device": dev["name"], "rule": rule, "severity": sev, "title": title,
            "detail": detail, "port": port, "fix": fix if fixable else None, "fixable": fixable, "disruptive": disruptive and fixable}


def config_findings(dev, cfg):
    out = []
    for m in re.finditer(r"^no spanning-tree vlan (\S+)", cfg, re.M):
        v = m.group(1)
        if all(VLAN.match(x) for x in re.split(r"[,-]", v)):
            out.append(_f(dev, "stp_disabled", "critical", f"Spanning tree disabled for VLAN {v}",
                          "Without STP a loop can create a broadcast storm that saturates every link and the switch CPU.",
                          fix=[f"spanning-tree vlan {v}"], key=v))
    if re.search(r"^spanning-tree mode pvst\s*$", cfg, re.M):
        out.append(_f(dev, "stp_legacy", "warning", "Legacy PVST spanning tree",
                      "Classic 802.1D convergence takes 30-50 s after a topology change, during which traffic is blocked. Rapid-PVST converges in about a second.",
                      fix=["spanning-tree mode rapid-pvst"], disruptive=True))
    if re.search(r"^no ip igmp snooping\s*$", cfg, re.M):
        out.append(_f(dev, "igmp_off", "warning", "IGMP snooping disabled",
                      "Multicast (IPTV, mDNS, cluster traffic) is flooded to every port in the VLAN instead of only to subscribers.",
                      fix=["ip igmp snooping"]))
    if re.search(r"^logging console\s*(debugging)?\s*$", cfg, re.M) or re.search(r"^logging console debugging", cfg, re.M):
        out.append(_f(dev, "console_debug", "info", "Debug-level logging to the console",
                      "Console logging at debug level can drive the CPU high on a busy switch and delay control-plane traffic.",
                      fix=["logging console warnings"]))
    for name, body in interface_blocks(cfg).items():
        if not NAME.match(name):
            continue
        bad = [l for l in body if re.match(r"^(speed (10|100)\s*$|duplex half\s*$)", l)]
        if bad:
            out.append(_f(dev, "hard_speed_duplex", "warning", "Port hard-coded to low speed / half duplex",
                          f"{name} has '{bad[0]}'. A forced 10/100 or half-duplex setting caps throughput (and mismatches an auto-negotiating peer, causing collisions and late errors).",
                          port=name, fix=[f"interface {name}", "no speed", "no duplex", "exit"], disruptive=True))
    return out


def live_findings(dev, ifs, nb, by_name, by_dev_ifs):
    out = []
    for i in ifs:
        sp = i["speed_mbps"] or 0
        if i["oper"] != 1:
            continue
        peak = max(i["in_bps"] or 0, i["out_bps"] or 0)
        if sp and peak:
            pct = peak / (sp * 1e6) * 100
            if pct >= 70:
                out.append(_f(dev, "saturated", "critical" if pct >= 90 else "warning", f"Link {pct:.0f}% utilised",
                              f"{i['name']} runs at {peak / 1e6:.0f} Mb/s on a {sp} Mb/s link. Consider a faster uplink or a link aggregation (LACP) group.",
                              port=i["name"]))
        if (i["err_delta"] or 0) > 0:
            out.append(_f(dev, "errors", "warning", "Port is accumulating errors",
                          f"{i['name']}: {i['err_delta']} new errors since the last poll ({i['err_total']} total). Typical causes: duplex/speed mismatch, bad cable or optic.", port=i["name"]))
        disc = (i["in_discards"] or 0) + (i["out_discards"] or 0)
        if disc > 1000 and sp and sp <= 1000:
            out.append(_f(dev, "discards", "info", "Port is dropping packets",
                          f"{i['name']}: {disc} discarded packets - usually congestion (queue overflow) on this port.", port=i["name"]))
        for n in nb.get(i["name"], []):
            peer = by_name.get((n["name"] or "").lower())
            pif = by_dev_ifs.get(peer["id"], {}).get(n["port"]) if peer else None
            if pif and pif["oper"] == 1 and pif["speed_mbps"] and sp and pif["speed_mbps"] != sp:
                lo = min(sp, pif["speed_mbps"])
                out.append(_f(dev, "speed_mismatch", "warning", "Link speed differs from the neighbor's port",
                              f"{i['name']} runs at {sp} Mb/s but {peer['name']} {n['port']} at {pif['speed_mbps']} Mb/s: the link is limited to {lo} Mb/s. "
                              "Check the cable, SFP type and hard-coded speed on either end.", port=i["name"]))
    return out


def analyze(device_ids=None):
    devs = [d for d in db.q("SELECT * FROM devices WHERE enabled=1 ORDER BY name COLLATE NOCASE") if not device_ids or d["id"] in device_ids]
    nbs, skipped, findings = collect.neighbors_by_port(), [], []
    allifs = {}
    for r in db.q("SELECT * FROM interfaces"):
        allifs.setdefault(r["device_id"], []).append(r)
    by_dev_ifs = {k: {i["name"]: i for i in v} for k, v in allifs.items()}
    by_name = {d["name"].lower(): d for d in db.q("SELECT id, name FROM devices")}
    for d in devs:
        dev = {"id": d["id"], "name": d["name"], "driver": d["driver"]}
        findings += live_findings(dev, allifs.get(d["id"], []), nbs.get(d["id"], {}), by_name, by_dev_ifs)
        b = db.one("SELECT ts, content FROM backups WHERE device_id=? ORDER BY ts DESC, id DESC LIMIT 1", (d["id"],))
        if b:
            findings += config_findings(dev, b["content"])
        else:
            skipped.append({"device": d["name"], "reason": "no config backup yet (config rules skipped)"})
    findings.sort(key=lambda f: (SEV.get(f["severity"], 9), f["device"], f["port"]))
    return {"findings": findings, "skipped": skipped, "generated": time.time(), "devices": len(devs)}


def fix(finding_ids, dry=True, user="admin"):
    """Apply the fixes of the given finding ids (re-derived now; stale or unknown ids are reported, never trusted)."""
    current = {f["id"]: f for f in analyze()["findings"]}
    per_dev, results = {}, []
    for fid in dict.fromkeys(finding_ids):
        f = current.get(fid)
        if not f:
            results.append({"device": fid, "host": "", "status": "skipped", "steps": [], "lines": "", "message": "no longer present (config or traffic changed) - re-run the analysis"})
        elif not f["fixable"]:
            results.append({"device": f["device"], "host": "", "status": "skipped", "steps": [], "lines": "", "message": "no automatic fix for this finding"})
        else:
            per_dev.setdefault(f["device_id"], []).append(f)

    def one(did):
        fs, dev = per_dev[did], core.load_device(did)
        lines = [l for f in fs for l in f["fix"]]
        res = {"device": dev["name"], "host": dev["host"], "status": "failed", "steps": [f["title"] + (f" ({f['port']})" if f["port"] else "") for f in fs],
               "lines": "\n".join(lines), "message": ""}
        if any(f["disruptive"] for f in fs):
            res["steps"].append("NOTE: briefly disruptive (STP reconvergence / link renegotiation)")
        try:
            if dry:
                res.update(status="dry", message="Dry run - nothing was changed.")
                return res
            drv = core.make_driver(dev)
            if "backup" in drv.caps():
                try:
                    core.store_backup(did, drv.get_config())
                    res["steps"].append("config backed up")
                except Exception as e:
                    res["steps"].append(f"WARNING: backup failed ({str(e)[:100]}), continuing")
            out = drv.push(lines, save=True)
            res["steps"].append("fix pushed and config saved" + (f": {str(out)[:100]}" if out else ""))
            res.update(status="ok", message="Applied. Re-run the analysis after the next poll to confirm.")
            db.add_event(did, "info", "analysis_fix", f"{dev['name']}: {len(fs)} analysis fix(es) applied by {user}")
        except Exception as e:
            res["message"] = str(e)[:400]
        finally:
            if not dry:
                db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                      (time.time(), did, None, user, 0, "ok" if res["status"] == "ok" else "failed", res["lines"],
                       ("analysis fixes\n" + "\n".join(res["steps"]) + "\n" + res["message"]).strip()))
        return res

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(per_dev)))) as ex:
        results += list(ex.map(one, list(per_dev)))
    return {"dry_run": dry, "results": results, "title": "Analysis fixes"}
