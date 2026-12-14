"""NetHub web app: REST API + single-page UI."""
import difflib
import hashlib
import ipaddress
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

from . import __version__, adopt, analyze, arubacfg, collect, config, core, crypto, db, drivers, export, features, lldppush, monitor, notify, vlansync, wifi

WEB = Path(__file__).parent / "web"
CRED_PUBLIC = ("username", "snmp_version", "snmp_user", "snmp_port", "ssh_port", "snmp_level",
               "snmp_auth_proto", "snmp_priv_proto")
CRED_SECRET = ("password", "enable", "ssh_key", "community", "snmp_auth_pass", "snmp_priv_pass")
_fails = {}


def _session_key():
    k = os.environ.get("NETHUB_SECRET_KEY")
    if k:
        return k
    f = config.DATA_DIR / "session.key"
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not f.exists():
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(32))
    return f.read_text().strip()


def _fp(pw_hash):
    return hashlib.sha256(("nethub-session|" + pw_hash).encode()).hexdigest()[:16]


_DUMMY = generate_password_hash("nethub-dummy-password")      # checked for unknown users so timing does not reveal valid usernames
LOGIN_RULES = ((300, 5, "ip+user"), (300, 20, "ip"))          # (window s, max failures, key)


def create_app():
    app = Flask(__name__, static_folder=str(WEB / "static"), static_url_path="/static")
    app.config.update(SECRET_KEY=_session_key(), SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_COOKIE_SECURE=config.SECURE_COOKIES, MAX_CONTENT_LENGTH=4 * 1024 * 1024,
                      PERMANENT_SESSION_LIFETIME=12 * 3600)
    if config.PROXY_HOPS:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=config.PROXY_HOPS, x_proto=config.PROXY_HOPS, x_host=0)   # real client IP behind nginx
    db.init()
    drivers.load_all()

    def err(msg, code=400):
        return jsonify(error=msg), code

    def current_user():
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            h = hashlib.sha256(auth[7:].encode()).hexdigest()
            t = db.one("SELECT * FROM api_tokens WHERE token_hash=?", (h,))
            if t:
                return {"username": "token:" + t["name"], "role": t["role"], "token": True}
            return None
        uid = session.get("uid")
        if uid:
            u = db.one("SELECT id, username, role, pw_hash FROM users WHERE id=?", (uid,))
            now = time.time()
            # a session dies when the password changes, the account is deleted, or it was idle too long
            if u and session.get("pwf") == _fp(u["pw_hash"]) and now - session.get("seen", 0) < config.IDLE_TIMEOUT:
                session["seen"] = now
                u.pop("pw_hash")
                return u
            session.clear()
        return None

    def api(role="viewer"):
        def deco(fn):
            @wraps(fn)
            def w(*a, **kw):
                u = current_user()
                if not u:
                    return err("authentication required", 401)
                if request.method not in ("GET", "HEAD"):
                    if u["role"] != "admin":
                        return err("read-only account", 403)
                    if not u.get("token") and request.headers.get("X-NetHub") != "1":
                        return err("missing X-NetHub header", 403)
                if role == "admin" and u["role"] != "admin":
                    return err("admin only", 403)
                request.user = u
                return fn(*a, **kw)
            return w
        return deco

    body = lambda: request.get_json(silent=True) or {}

    # ---------------- auth ----------------
    @app.get("/")
    def index():
        return send_from_directory(WEB, "index.html")

    @app.get("/api/health")
    def health():
        db.one("SELECT 1")
        return jsonify(ok=True, version=__version__)

    @app.post("/api/login")
    def login():
        ip, now, d = request.remote_addr or "?", time.time(), body()
        name = str(d.get("username", ""))[:80]
        db.ex("DELETE FROM login_attempts WHERE ts<?", (now - 3600,))
        for window, limit, key in LOGIN_RULES:
            q = "SELECT COUNT(*) n FROM login_attempts WHERE ts>? AND ip=?" + (" AND username=?" if key == "ip+user" else "")
            n = db.one(q, (now - window, ip) + ((name,) if key == "ip+user" else ()))["n"]
            if n >= limit:
                db.add_event(None, "warning", "auth", f"Login throttled for {name or '(blank)'} from {ip} after repeated failures", dedup=f"auth-throttle:{ip}:{name}", cooldown=900)
                r = err("too many attempts, try again in a few minutes", 429)
                r[0].headers["Retry-After"] = str(window)
                return r
        u = db.one("SELECT * FROM users WHERE username=?", (name,))
        ok = check_password_hash(u["pw_hash"] if u else _DUMMY, str(d.get("password", "")))
        if not u or not ok:
            db.ex("INSERT INTO login_attempts(ts,ip,username) VALUES(?,?,?)", (now, ip, name))
            db.add_event(None, "info", "auth", f"Failed login for {name or '(blank)'} from {ip}", dedup=f"auth-fail:{ip}:{name}", cooldown=300)
            return err("invalid username or password", 401)
        db.ex("DELETE FROM login_attempts WHERE ip=? AND username=?", (ip, name))
        session.clear()
        session.permanent = True
        session["uid"], session["pwf"], session["seen"] = u["id"], _fp(u["pw_hash"]), now
        return jsonify(username=u["username"], role=u["role"], version=__version__)

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get("/api/me")
    def me():
        u = current_user()
        return jsonify(username=u["username"], role=u["role"], version=__version__) if u else err("no session", 401)

    # ---------------- helpers ----------------
    def dev_out(d):
        d = core.device_row(dict(d))
        cls = drivers.get(d["driver"])
        d["caps"] = sorted(cls.capabilities)
        d["vendor"] = d.get("vendor") or cls.vendor
        return d

    def clean_device(d, partial=False):
        out = {}
        if "name" in d or not partial:
            out["name"] = (d.get("name") or "").strip()
            if not out["name"]:
                raise ValueError("name required")
        if "host" in d or not partial:
            out["host"] = (d.get("host") or "").strip()
            if not out["host"]:
                raise ValueError("host required")
        if "driver" in d:
            if d["driver"] not in drivers.REGISTRY:
                raise ValueError("unknown driver")
            out["driver"] = d["driver"]
        for k in ("vendor", "model", "site", "tags"):
            if k in d:
                out[k] = str(d[k] or "")
        for k in ("cred_id", "group_id"):
            if k in d:
                out[k] = int(d[k]) if d[k] not in (None, "", 0) else None
        if "vars" in d:
            v = d["vars"]
            if isinstance(v, str):
                v = json.loads(v or "{}")
            if not isinstance(v, dict):
                raise ValueError("vars must be an object")
            out["vars"] = json.dumps(v)
        if "enabled" in d:
            out["enabled"] = 1 if d["enabled"] else 0
        if "poll_interval" in d:
            out["poll_interval"] = int(d["poll_interval"]) if d["poll_interval"] else None
        return out

    # ---------------- summary / devices ----------------
    @app.get("/api/summary")
    @api()
    def summary():
        now = time.time()
        by_status = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM devices WHERE enabled=1 GROUP BY status")}
        vendors = db.q("SELECT COALESCE(NULLIF(vendor,''),'Unknown') vendor, COUNT(*) n, SUM(status='up') up, SUM(status='down') down "
                       "FROM devices GROUP BY 1 ORDER BY n DESC")
        ev = {r["severity"]: r["n"] for r in db.q(
            "SELECT severity, COUNT(*) n FROM events WHERE acked=0 AND ts>? GROUP BY severity", (now - 86400,))}
        tot = db.one("SELECT COALESCE(SUM(in_bps),0) i, COALESCE(SUM(out_bps),0) o, COUNT(*) n FROM devices WHERE enabled=1")
        bad_if = db.q("SELECT d.id device_id, d.name device, i.name, i.err_delta, i.err_total FROM interfaces i "
                      "JOIN devices d ON d.id=i.device_id WHERE i.err_delta>0 ORDER BY i.err_delta DESC LIMIT 8")
        top = db.q("SELECT id, name, in_bps+out_bps bps FROM devices WHERE enabled=1 ORDER BY bps DESC LIMIT 5")
        down = db.q("SELECT id, name, host, last_seen FROM devices WHERE status='down' AND enabled=1 ORDER BY name LIMIT 20")
        series = db.q("SELECT CAST(ts/300 AS INT)*300 t, key, SUM(value) v FROM (SELECT ts,key,value FROM metrics "
                      "WHERE key IN ('in_bps','out_bps') AND ts>?) GROUP BY t, key ORDER BY t", (now - 6 * 3600,))
        return jsonify(status=by_status, vendors=vendors, events=ev, total=tot, bad_interfaces=bad_if, top_talkers=top,
                       down=down, traffic=series, poller_age=(db.one("SELECT MAX(last_poll) m FROM devices") or {}).get("m"))

    @app.get("/api/devices")
    @api()
    def devices_list():
        where, args = ["1=1"], []
        for col in ("status", "vendor", "site", "driver", "group_id"):
            if request.args.get(col):
                where.append(f"d.{col}=?")
                args.append(request.args[col])
        if request.args.get("q"):
            where.append("(d.name LIKE ? OR d.host LIKE ? OR d.tags LIKE ? OR d.model LIKE ?)")
            args += [f"%{request.args['q']}%"] * 4
        lim = min(int(request.args.get("limit", 500)), 2000)
        off = int(request.args.get("offset", 0))
        w = " AND ".join(where)
        total = db.one(f"SELECT COUNT(*) n FROM devices d WHERE {w}", args)["n"]
        rows = db.q(f"SELECT d.*, g.name group_name, c.name cred_name FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                    f"LEFT JOIN credentials c ON c.id=d.cred_id WHERE {w} ORDER BY d.name LIMIT ? OFFSET ?", (*args, lim, off))
        return jsonify(total=total, items=[dev_out(r) for r in rows])

    @app.post("/api/devices")
    @api()
    def devices_create():
        try:
            d = clean_device(body())
            d.setdefault("driver", "generic")
            d["created"] = time.time()
            cols = ",".join(d)
            did = db.ex(f"INSERT INTO devices({cols}) VALUES({','.join('?' * len(d))})", tuple(d.values()))
        except ValueError as e:
            return err(str(e))
        except Exception as e:
            return err("could not create device: " + str(e).replace("UNIQUE constraint failed: devices.", "duplicate "))
        return jsonify(dev_out(db.one("SELECT * FROM devices WHERE id=?", (did,)))), 201

    @app.get("/api/devices/<int:i>")
    @api()
    def device_get(i):
        d = db.one("SELECT d.*, g.name group_name, c.name cred_name FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                   "LEFT JOIN credentials c ON c.id=d.cred_id WHERE d.id=?", (i,))
        return jsonify(dev_out(d)) if d else err("not found", 404)

    @app.put("/api/devices/<int:i>")
    @api()
    def device_update(i):
        try:
            d = clean_device(body(), partial=True)
            if not d:
                return err("nothing to update")
            db.ex(f"UPDATE devices SET {','.join(k + '=?' for k in d)} WHERE id=?", (*d.values(), i))
        except ValueError as e:
            return err(str(e))
        except Exception as e:
            return err(str(e))
        return device_get(i)

    @app.delete("/api/devices/<int:i>")
    @api()
    def device_delete(i):
        db.ex("DELETE FROM devices WHERE id=?", (i,))
        return jsonify(ok=True)

    @app.get("/api/interfaces")
    @api()
    def interfaces_all():
        """Every configured device with its interfaces (devices without interface data are included, with the reason)."""
        by = {}
        for r in db.q("SELECT * FROM interfaces ORDER BY device_id, ifindex"):
            by.setdefault(r["device_id"], []).append(r)
        out, nb = [], collect.neighbors_by_port()
        for d in db.q("SELECT id, name, host, vendor, model, status, driver, enabled, last_error, last_poll, site FROM devices ORDER BY name COLLATE NOCASE"):
            ifs = [dict(i, neighbors=nb.get(d["id"], {}).get(i["name"], [])) for i in by.get(d["id"], [])]
            try:
                can = "interfaces" in core.make_driver(core.load_device(d["id"])).caps()
            except Exception:
                can = False
            out.append(dict(d, interfaces=ifs, supported=can, up=sum(1 for i in ifs if i["oper"] == 1),
                            down=sum(1 for i in ifs if i["oper"] != 1 and i["admin"] == 1),
                            errors=sum(i["err_delta"] or 0 for i in ifs)))
        return jsonify(devices=out)

    @app.get("/api/devices/<int:i>/wan")
    @api()
    def device_wan(i):
        dev = core.load_device(i)
        if not dev:
            return err("not found", 404)
        try:
            drv = core.make_driver(dev)
            if "wan" not in drv.caps():
                return err("this device has no WAN view", 404)
            return jsonify(drv.wan())
        except Exception as e:
            return err(str(e), 502)

    @app.get("/api/guests")
    @api()
    def guests_all():
        """VMs and containers of every Proxmox host (collected every 5 min)."""
        g = collect.guests_list()
        st = {r["device_id"]: r for r in db.q("SELECT device_id, ts, ok, error FROM collect_state WHERE kind='guests'")}
        hosts = [dict(id=d["id"], name=d["name"], ts=(st.get(d["id"]) or {}).get("ts"), error=(st.get(d["id"]) or {}).get("error"))
                 for d in db.q("SELECT id, name, driver FROM devices ORDER BY name COLLATE NOCASE") if "guests" in drivers.get(d["driver"]).capabilities]
        return jsonify(guests=g, hosts=hosts, running=sum(1 for x in g if x["status"] == "running"))

    @app.get("/api/devices/<int:i>/guests")
    @api()
    def device_guests(i):
        return jsonify(collect.guests_list(i))

    @app.get("/api/devices/<int:i>/interfaces")
    @api()
    def device_ifaces(i):
        nb = collect.neighbors_by_port(i).get(i, {})
        return jsonify([dict(r, neighbors=nb.get(r["name"], [])) for r in db.q("SELECT * FROM interfaces WHERE device_id=? ORDER BY ifindex", (i,))])

    @app.get("/api/devices/<int:i>/metrics")
    @api()
    def device_metrics(i):
        hours = min(float(request.args.get("hours", 24)), 24 * 90)
        keys = request.args.get("keys", "in_bps,out_bps,latency_ms,errors").split(",")
        bucket = max(60, int(hours * 3600 / 240))
        out = {}
        for k in keys:
            out[k] = db.q("SELECT CAST(ts/? AS INT)*? t, AVG(value) v FROM metrics WHERE device_id=? AND key=? AND ts>? "
                          "GROUP BY t ORDER BY t", (bucket, bucket, i, k, time.time() - hours * 3600))
        return jsonify(out)

    @app.post("/api/devices/<int:i>/poll")
    @api()
    def device_poll(i):
        monitor.poll_device(i)
        return device_get(i)

    @app.post("/api/devices/<int:i>/test")
    @api()
    def device_test(i):
        dev = core.load_device(i)
        if not dev:
            return err("not found", 404)
        try:
            drv = core.make_driver(dev)
            up, ms = core.reachable(dev, drv)
            res = {"reachable": up, "latency_ms": ms}
            if up:
                res["identity"] = drv.identify()
            return jsonify(res)
        except Exception as e:
            return jsonify(reachable=False, error=str(e))

    # ---------------- config backups / push ----------------
    @app.get("/api/devices/<int:i>/backups")
    @api()
    def backups_list(i):
        return jsonify(db.q("SELECT id, ts, sha, LENGTH(content) size FROM backups WHERE device_id=? ORDER BY ts DESC, id DESC LIMIT 100", (i,)))

    @app.post("/api/devices/<int:i>/backup")
    @api()
    def backup_now(i):
        dev = core.load_device(i)
        if not dev:
            return err("not found", 404)
        try:
            changed, bid = core.backup_device(dev)
        except Exception as e:
            return err(str(e), 502)
        return jsonify(changed=changed, id=bid)

    @app.get("/api/backups/<int:b>")
    @api()
    def backup_get(b):
        r = db.one("SELECT * FROM backups WHERE id=?", (b,))
        if not r:
            return err("not found", 404)
        prev = request.args.get("against")
        if prev:
            a = db.one("SELECT content FROM backups WHERE id=?", (prev,))
            if a:
                r["diff"] = "".join(difflib.unified_diff(a["content"].splitlines(True), r["content"].splitlines(True),
                                                         f"backup {prev}", f"backup {b}"))
        return jsonify(r)

    def run_push(dev, lines, tpl_id, dry, save, user):
        job = {"ts": time.time(), "device_id": dev["id"], "template_id": tpl_id, "user": user, "dry_run": int(dry),
               "rendered": "\n".join(lines), "status": "ok", "output": ""}
        try:
            drv = core.make_driver(dev)
            if "push" not in drv.caps():
                raise drivers.DriverError(f"{drv.label} does not support config push")
            if dry:
                job["output"] = f"DRY RUN - {len(lines)} line(s) would be sent to {dev['name']}; nothing was changed."
            else:
                try:
                    core.backup_device(dev)           # safety net: snapshot before touching the device
                except Exception as e:
                    raise drivers.DriverError(f"pre-change backup failed, aborting: {e}")
                job["output"] = drv.push(lines, save=save)
                db.add_event(dev["id"], "info", "config_push", f"Config pushed by {user} ({len(lines)} lines)")
        except Exception as e:
            job["status"], job["output"] = "failed", str(e)
            if not dry:
                db.add_event(dev["id"], "warning", "config_push_failed", f"Config push failed: {str(e)[:200]}")
        job["id"] = db.ex("INSERT INTO jobs(ts,device_id,template_id,user,dry_run,status,rendered,output) VALUES(?,?,?,?,?,?,?,?)",
                          (job["ts"], job["device_id"], tpl_id, user, job["dry_run"], job["status"], job["rendered"], job["output"]))
        job["device"] = dev["name"]
        return job

    @app.post("/api/push")
    @api()
    def push_many():
        """Render a template (or raw text) per device and push. dry_run defaults to TRUE."""
        d = body()
        dry = d.get("dry_run", True) is not False
        ids = [int(x) for x in d.get("device_ids", [])]
        if d.get("group_id"):
            ids += [r["id"] for r in db.q("SELECT id FROM devices WHERE group_id=?", (d["group_id"],))]
        if d.get("tag"):
            ids += [r["id"] for r in db.q("SELECT id FROM devices WHERE (','||tags||',') LIKE ?", (f"%,{d['tag']},%",))]
        ids = sorted(set(ids))
        if not ids:
            return err("no target devices")
        if len(ids) > 200:
            return err("too many targets for one job (max 200)")
        tpl_id, text = d.get("template_id"), d.get("text")
        if tpl_id:
            t = db.one("SELECT * FROM templates WHERE id=?", (tpl_id,))
            if not t:
                return err("template not found", 404)
            text = t["body"]
        if not text:
            return err("template_id or text required")
        user = request.user["username"]

        def one(i):
            dev = core.load_device(i)
            if not dev:
                return None
            try:
                lines = core.render(text, dev, d.get("vars"))
            except ValueError as e:
                return {"device": dev["name"], "device_id": i, "status": "failed", "output": str(e), "rendered": ""}
            if not lines:
                return {"device": dev["name"], "device_id": i, "status": "failed", "output": "template rendered empty", "rendered": ""}
            return run_push(dev, lines, tpl_id, dry, d.get("save", True), user)
        with ThreadPoolExecutor(max_workers=min(8, len(ids))) as ex:
            jobs = [j for j in ex.map(one, ids) if j]
        return jsonify(dry_run=dry, jobs=jobs)

    @app.get("/api/jobs")
    @api()
    def jobs_list():
        w, a = "1=1", []
        if request.args.get("device_id"):
            w, a = "j.device_id=?", [request.args["device_id"]]
        return jsonify(db.q(f"SELECT j.*, d.name device FROM jobs j JOIN devices d ON d.id=j.device_id WHERE {w} "
                            "ORDER BY j.ts DESC LIMIT 100", a))

    # ---------------- credentials / groups / templates ----------------
    @app.get("/api/credentials")
    @api()
    def creds_list():
        out = []
        for r in db.q("SELECT id, name, data_enc FROM credentials ORDER BY name"):
            data = crypto.dec(r["data_enc"])
            o = {"id": r["id"], "name": r["name"]}
            o.update({k: data.get(k) for k in CRED_PUBLIC if k in data})
            o.update({f"has_{k}": bool(data.get(k)) for k in CRED_SECRET})
            out.append(o)
        return jsonify(out)

    @app.route("/api/credentials", methods=["POST"])
    @app.route("/api/credentials/<int:i>", methods=["PUT"])
    @api("admin")
    def cred_save(i=None):
        d = body()
        cur = {}
        if i:
            r = db.one("SELECT * FROM credentials WHERE id=?", (i,))
            if not r:
                return err("not found", 404)
            cur = crypto.dec(r["data_enc"])
        for k in CRED_PUBLIC:
            if k in d:
                cur[k] = d[k]
        for k in CRED_SECRET:
            if d.get(k):
                cur[k] = d[k]
            if d.get("clear_" + k):
                cur.pop(k, None)
        name = (d.get("name") or "").strip()
        try:
            if i:
                db.ex("UPDATE credentials SET name=COALESCE(NULLIF(?,''),name), data_enc=? WHERE id=?", (name, crypto.enc(cur), i))
            else:
                if not name:
                    return err("name required")
                i = db.ex("INSERT INTO credentials(name,data_enc) VALUES(?,?)", (name, crypto.enc(cur)))
        except Exception as e:
            return err(str(e))
        return jsonify(id=i), 201

    @app.delete("/api/credentials/<int:i>")
    @api("admin")
    def cred_del(i):
        db.ex("DELETE FROM credentials WHERE id=?", (i,))
        return jsonify(ok=True)

    @app.get("/api/groups")
    @api()
    def groups_list():
        return jsonify(db.q("SELECT g.*, (SELECT COUNT(*) FROM devices d WHERE d.group_id=g.id) devices FROM groups g ORDER BY name"))

    @app.route("/api/groups", methods=["POST"])
    @app.route("/api/groups/<int:i>", methods=["PUT"])
    @api()
    def group_save(i=None):
        d = body()
        v = d.get("vars", {})
        v = json.loads(v) if isinstance(v, str) and v else (v or {})
        try:
            if i:
                db.ex("UPDATE groups SET name=COALESCE(NULLIF(?,''),name), vars=? WHERE id=?", (d.get("name", ""), json.dumps(v), i))
            else:
                i = db.ex("INSERT INTO groups(name,vars) VALUES(?,?)", (d["name"].strip(), json.dumps(v)))
        except Exception as e:
            return err(str(e))
        return jsonify(id=i), 201

    @app.delete("/api/groups/<int:i>")
    @api()
    def group_del(i):
        db.ex("DELETE FROM groups WHERE id=?", (i,))
        return jsonify(ok=True)

    @app.get("/api/templates")
    @api()
    def tpl_list():
        return jsonify(db.q("SELECT * FROM templates ORDER BY name"))

    @app.route("/api/templates", methods=["POST"])
    @app.route("/api/templates/<int:i>", methods=["PUT"])
    @api()
    def tpl_save(i=None):
        d = body()
        try:
            if i:
                db.ex("UPDATE templates SET name=?, driver=?, description=?, body=? WHERE id=?",
                      (d["name"], d.get("driver", ""), d.get("description", ""), d["body"], i))
            else:
                i = db.ex("INSERT INTO templates(name,driver,description,body) VALUES(?,?,?,?)",
                          (d["name"], d.get("driver", ""), d.get("description", ""), d["body"]))
        except KeyError as e:
            return err(f"{e} required")
        except Exception as e:
            return err(str(e))
        return jsonify(id=i), 201

    @app.delete("/api/templates/<int:i>")
    @api()
    def tpl_del(i):
        db.ex("DELETE FROM templates WHERE id=?", (i,))
        return jsonify(ok=True)

    @app.post("/api/templates/preview")
    @api()
    def tpl_preview():
        d = body()
        dev = core.load_device(int(d.get("device_id", 0)))
        if not dev:
            return err("pick a device to preview against")
        try:
            return jsonify(lines=core.render(d.get("body", ""), dev, d.get("vars")))
        except ValueError as e:
            return err(str(e))

    # ---------------- events ----------------
    @app.get("/api/events")
    @api()
    def events_list():
        w, a = ["1=1"], []
        for k, col in (("severity", "e.severity"), ("device_id", "e.device_id"), ("kind", "e.kind")):
            if request.args.get(k):
                w.append(f"{col}=?")
                a.append(request.args[k])
        if request.args.get("acked") in ("0", "1"):
            w.append("e.acked=?")
            a.append(int(request.args["acked"]))
        if request.args.get("since"):
            w.append("e.ts>?")
            a.append(time.time() - float(request.args["since"]) * 3600)
        lim = min(int(request.args.get("limit", 200)), 1000)
        return jsonify(db.q(f"SELECT e.*, d.name device FROM events e LEFT JOIN devices d ON d.id=e.device_id "
                            f"WHERE {' AND '.join(w)} ORDER BY e.ts DESC LIMIT ?", (*a, lim)))

    @app.post("/api/events/ack")
    @api()
    def events_ack():
        d = body()
        if d.get("all"):
            db.ex("UPDATE events SET acked=1 WHERE acked=0")
        else:
            ids = [int(x) for x in d.get("ids", [])]
            if ids:
                db.ex(f"UPDATE events SET acked=1 WHERE id IN ({','.join('?' * len(ids))})", ids)
        return jsonify(ok=True)

    # ---------------- discovery / inventory ----------------
    @app.post("/api/discovery")
    @api()
    def discover():
        d = body()
        try:
            net = ipaddress.ip_network(d.get("cidr", ""), strict=False)
        except ValueError:
            return err("invalid CIDR")
        hosts = [str(h) for h in net.hosts()]
        if len(hosts) > 1024:
            return err("max 1024 addresses per scan (use /22 or smaller)")
        cred = core.load_cred(d.get("cred_id"))
        known = {r["host"] for r in db.q("SELECT host FROM devices")}
        from . import snmp

        def probe(h):
            ms = core.ping(h, 1)
            if ms is None:
                ms = core.tcp_check(h, (22, 443, 80), 1)
            if ms is None:
                return None
            r = {"host": h, "latency_ms": round(ms, 1), "known": h in known, "driver": "generic", "sysdescr": ""}
            if cred.get("community") or cred.get("snmp_user"):
                try:
                    i = snmp.identity(cred, h, 2)
                    r.update(sysdescr=i["sysdescr"][:160], name=i["sysname"], driver=drivers.detect(i["sysdescr"], i["sysobjid"]))
                except Exception:
                    pass
            return r
        with ThreadPoolExecutor(max_workers=64) as ex:
            found = [r for r in ex.map(probe, hosts) if r]
        return jsonify(scanned=len(hosts), found=found)

    @app.post("/api/discovery/import")
    @api()
    def discover_import():
        n = 0
        for h in body().get("devices", []):
            try:
                db.ex("INSERT INTO devices(name,host,driver,cred_id,site,created) VALUES(?,?,?,?,?,?)",
                      (h.get("name") or h["host"], h["host"], h.get("driver", "generic"), h.get("cred_id") or None,
                       h.get("site", ""), time.time()))
                n += 1
            except Exception:
                pass
        return jsonify(imported=n)

    @app.post("/api/devices/<int:i>/inventory-import")
    @api()
    def inventory_import(i):
        dev = core.load_device(i)
        try:
            items = core.make_driver(dev).inventory()
        except Exception as e:
            return err(str(e), 502)
        n = upd = 0
        for it in items:
            if not it.get("host"):
                continue
            dvars = json.dumps({"controller": dev["id"], "unifi_mac": it.get("mac", "")}) if dev["driver"] == "ubiquiti_unifi" else "{}"
            drv_key = "unifi_device" if dev["driver"] == "ubiquiti_unifi" else "generic"
            ex = db.one("SELECT id, driver FROM devices WHERE host=?", (it["host"],))
            if ex:                       # already known: upgrade plain 'generic' entries so ports/VLANs show up
                if ex["driver"] == "generic" and drv_key == "unifi_device":
                    db.ex("UPDATE devices SET driver=?, vars=? WHERE id=?", (drv_key, dvars, ex["id"]))
                    upd += 1
                continue
            try:
                db.ex("INSERT INTO devices(name,host,vendor,model,firmware,driver,vars,group_id,site,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (it["name"], it["host"], dev["vendor"] or "Ubiquiti", it.get("model", ""), it.get("firmware", ""),
                       drv_key, dvars, dev.get("group_id"), dev.get("site", ""), time.time()))
                n += 1
            except Exception:
                pass
        return jsonify(imported=n, updated=upd, total=len(items))

    # ---------------- VLANs / connections / SNMP ----------------
    @app.get("/api/vlans")
    @api()
    def vlans_list():
        st = {r["device_id"]: r for r in db.q("SELECT device_id, ts, ok, error, count FROM collect_state WHERE kind='vlans'")}
        return jsonify(vlans=collect.vlan_overview(),
                       sources={"ok": sum(1 for r in st.values() if r["ok"]), "failed": [
                           {"device_id": i, "error": r["error"], "device": (core.load_device(i) or {}).get("name")}
                           for i, r in st.items() if not r["ok"]]})

    @app.get("/api/clients")
    @api()
    def clients_list():
        a = request.args
        res = collect.merged_clients(a.get("q", ""), int(a["device_id"]) if a.get("device_id") else None,
                                     int(a["vlan"]) if a.get("vlan") else None, a.get("kind", ""),
                                     a.get("edge_only") == "1", min(int(a.get("limit", 1000)), 20000),
                                     a.get("infra") if a.get("infra") in ("hide", "only") else "all")
        st = db.q("SELECT cs.device_id, d.name device, cs.ts, cs.error FROM collect_state cs JOIN devices d ON d.id=cs.device_id "
                  "WHERE cs.kind='clients' AND cs.ok=0")
        res["failed"] = st
        res["last_collected"] = (db.one("SELECT MAX(ts) m FROM collect_state WHERE kind='clients' AND ok=1") or {}).get("m")
        return jsonify(res)

    @app.post("/api/clients/flag")
    @api()
    def clients_flag():
        """{mac, infra: true|false|null}: mark a client as network equipment, as a normal client, or clear the mark."""
        d = body()
        mac = collect.norm_mac(d.get("mac"))
        if not mac:
            return err("invalid MAC address")
        if d.get("infra") is None:
            db.ex("DELETE FROM client_flags WHERE mac=?", (mac,))
        else:
            db.ex("INSERT INTO client_flags(mac,infra,ts) VALUES(?,?,?) ON CONFLICT(mac) DO UPDATE SET infra=excluded.infra, ts=excluded.ts",
                  (mac, 1 if d["infra"] else 0, time.time()))
        return jsonify(ok=True)

    @app.post("/api/collect")
    @api()
    def collect_now():
        """Collect now for one device (device_id) or all collectable devices. kinds: vlans, clients."""
        d = body()
        kinds = [k for k in d.get("kinds", ["vlans", "clients", "neighbors", "guests"]) if k in collect.INTERVALS]
        ids = [int(d["device_id"])] if d.get("device_id") else [r["id"] for r in db.q("SELECT id FROM devices WHERE enabled=1 AND status!='down'")]

        def one(i):
            dev = core.load_device(i)
            if not dev:
                return None
            return i, collect.collect(dev, core.make_driver(dev), kinds, force=True)
        with ThreadPoolExecutor(max_workers=8) as ex:
            res = [r for r in ex.map(one, ids[:500]) if r]
        return jsonify(devices=len(res), results={i: r for i, r in res if r})

    @app.get("/api/snmp")
    @api()
    def snmp_overview():
        creds = {}
        for r in db.q("SELECT id, name, data_enc FROM credentials"):
            c = crypto.dec(r["data_enc"])
            has = bool(c.get("community") or c.get("snmp_user"))
            creds[r["id"]] = {"id": r["id"], "name": r["name"], "snmp": has, "version": str(c.get("snmp_version", "2c")) if has else None,
                              "auth": f"v3 user {c['snmp_user']}" if c.get("snmp_user") and str(c.get("snmp_version")) == "3" else
                                      "community" if c.get("community") else None}
        rows = db.q("SELECT d.id, d.name, d.host, d.driver, d.vendor, d.status, d.cred_id, d.site, s.ts, s.ok, s.sysname, s.location, "
                    "s.contact, s.descr, s.error FROM devices d LEFT JOIN snmp_state s ON s.device_id=d.id ORDER BY d.name")
        for r in rows:
            c = creds.get(r["cred_id"])
            r["cred_name"], r["snmp_enabled"] = (c or {}).get("name"), bool(c and c["snmp"])
            r["version"], r["auth"] = (c or {}).get("version"), (c or {}).get("auth")
            r["can_snmp"] = "snmp" in drivers.get(r["driver"]).capabilities
        for c in creds.values():
            c["devices"] = sum(1 for r in rows if r["cred_id"] == c["id"])
        return jsonify(devices=rows, credentials=[c for c in creds.values() if c["snmp"]])

    @app.get("/api/export/snmp")
    @api()
    def export_snmp():
        """SNMP settings for NetBox. Secrets are only included for admins who explicitly ask (and that is logged)."""
        a = request.args
        secrets_on = a.get("secrets") == "1"
        if secrets_on and request.user["role"] != "admin":
            return err("only admins can export secrets", 403)
        try:
            text, name, mime = export.build(a.get("format", "netbox-devices"), secrets_on, a.get("all") != "1", a.get("netbox", "4"),
                                            a.get("role") or "network-device", a.get("device_type", ""), a.get("site", ""))
        except ValueError as e:
            return err(str(e))
        if secrets_on:
            db.add_event(None, "warning", "export_secrets", f"{request.user.get('username', '?')} exported SNMP settings including secrets ({a.get('format', 'netbox-devices')})")
        return Response(text, mimetype=mime, headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    def snmp_test_one(i):
        dev = core.load_device(i)
        drv = core.make_driver(dev)
        now = time.time()
        if not drv.has_snmp():
            res = {"ok": False, "error": "no SNMP credentials assigned"}
        else:
            try:
                from . import snmp as _s
                t = drv.settings.get("snmp_timeout", 3)
                ident = _s.identity(drv.cred, dev["host"], t)
                res = {"ok": True, **{k: ident.get(k) for k in ("sysname", "location", "contact", "sysdescr", "uptime_s")}}
            except Exception as e:
                res = {"ok": False, "error": str(e)[:300]}
        db.ex("INSERT INTO snmp_state(device_id,ts,ok,sysname,location,contact,descr,error) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(device_id) DO UPDATE SET "
              "ts=excluded.ts, ok=excluded.ok, sysname=excluded.sysname, location=excluded.location, contact=excluded.contact, "
              "descr=excluded.descr, error=excluded.error",
              (i, now, int(res["ok"]), res.get("sysname"), res.get("location"), res.get("contact"), (res.get("sysdescr") or "")[:300], res.get("error")))
        return res

    @app.post("/api/devices/<int:i>/snmp-test")
    @api()
    def snmp_test(i):
        return jsonify(snmp_test_one(i)) if core.load_device(i) else err("not found", 404)

    @app.post("/api/snmp/test-all")
    @api()
    def snmp_test_all():
        ids = [r["id"] for r in db.q("SELECT id FROM devices WHERE enabled=1 AND cred_id IS NOT NULL")][:500]
        with ThreadPoolExecutor(max_workers=16) as ex:
            res = list(ex.map(snmp_test_one, ids))
        return jsonify(tested=len(res), ok=sum(1 for r in res if r["ok"]), failed=sum(1 for r in res if not r["ok"]))

    # ---------------- WiFi ----------------
    @app.get("/api/wifi")
    @api()
    def wifi_overview():
        return jsonify(wifi.overview())

    def _wifi_targets(d):
        ids = [int(i) for i in d.get("device_ids", []) if str(i).isdigit()]
        if not ids:
            raise wifi.SpecError("pick at least one device")
        if len(ids) > 100:
            raise wifi.SpecError("max 100 devices per run")
        return ids

    @app.post("/api/wifi/ssid")
    @api()
    def wifi_ssid():
        """Create or update one SSID on the chosen devices (UniFi controllers, OpenWrt APs):
        {device_ids, name, match?, passphrase?, security?, vlan?, network?, hidden?, enabled?, bands?, dry_run (default TRUE)}"""
        d = body()
        try:
            spec, ids = wifi.build_ssid_spec(d), _wifi_targets(d)
        except wifi.SpecError as e:
            return err(str(e))
        return jsonify(wifi.apply_ssid(ids, spec, d.get("dry_run", True) is not False, request.user["username"]))

    @app.post("/api/wifi/radio")
    @api()
    def wifi_radio():
        """{device_id, radio_id, channel?, width?, txpower?, dry_run (default TRUE)}"""
        d = body()
        try:
            spec = wifi.build_radio_spec(d)
        except wifi.SpecError as e:
            return err(str(e))
        if not str(d.get("device_id", "")).isdigit() or not core.load_device(int(d["device_id"])):
            return err("device not found")
        return jsonify(wifi.apply_radio(int(d["device_id"]), spec, d.get("dry_run", True) is not False, request.user["username"]))

    @app.get("/api/vlans/sync-plan")
    @api()
    def vlans_sync_plan():
        return jsonify(plan=vlansync.plan())

    @app.post("/api/vlans/sync")
    @api()
    def vlans_sync():
        """Rename VLANs so every device uses one name: {names:{"10":"users"}, vlans:[10,20]|omitted, dry_run (default TRUE)}"""
        d = body()
        names = d.get("names") or {}
        if not isinstance(names, dict) or any(not str(k).isdigit() or not isinstance(v, str) for k, v in names.items()):
            return err("names must map VLAN ids to names")
        only = {int(x) for x in d["vlans"]} if d.get("vlans") else None
        if only is not None and only & vlansync.RESERVED:
            return err("VLAN 1 and 1002-1005 are reserved and cannot be renamed")
        dry = d.get("dry_run", True) is not False
        return jsonify(vlansync.run(names, only, dry, request.user["username"]))

    @app.post("/api/adopt")
    @api()
    def adopt_devices():
        """Enable SNMP on devices over SSH, verify it, then save the credential and start monitoring.
        {device_ids:[...], hosts:[{host,name,driver}], ssh_cred_id, version, community|snmp_user..., location, contact,
         new_cred_name, dry_run (default TRUE)}"""
        d = body()
        try:
            spec, generated = adopt.build_spec(d)
        except adopt.SpecError as e:
            return err(str(e))
        targets = [{"device_id": int(i)} for i in d.get("device_ids", [])] + [dict(h) for h in d.get("hosts", [])]
        if not targets:
            return err("no devices selected")
        if len(targets) > 100:
            return err("max 100 devices per run")
        cid = int(d["ssh_cred_id"]) if d.get("ssh_cred_id") else None
        if cid and not db.one("SELECT 1 x FROM credentials WHERE id=?", (cid,)):
            return err("credential not found")
        dry = d.get("dry_run", True) is not False
        r = adopt.run(targets, spec, cid, d.get("new_cred_name", ""), dry, request.user["username"], db.get_settings())
        if generated and not dry and any(x["status"] == "ok" for x in r["results"]):
            r["generated_community"] = spec["community"]       # shown once; it is also stored (encrypted) in the credential
        r["generated"] = generated
        return jsonify(r)

    def update_status():
        import json as _json
        st = {}
        try:
            st = _json.loads(config.UPDATE_STATUS.read_text())
        except (OSError, ValueError):
            pass
        mode = "notify"
        try:
            for line in config.UPDATE_CONF.read_text().splitlines():
                if line.startswith("MODE=") and line[5:].strip() in ("off", "notify", "auto"):
                    mode = line[5:].strip()
        except OSError:
            mode = "unknown"
        try:
            has_key = "BEGIN PUBLIC KEY" in config.UPDATE_SIGNERS.read_text()
        except OSError:
            has_key = False
        st.update(current=__version__, mode=mode, signing_key=has_key, pending=os.path.lexists(config.UPDATE_REQUEST))
        return st

    @app.get("/api/update")
    @api("admin")
    def update_get():
        st = update_status()
        if st.get("available") and st.get("latest"):
            db.add_event(None, "info", "update", f"NetHub {st['latest']} is available (running {__version__})", dedup=f"update-available:{st['latest']}", cooldown=7 * 86400)
        return jsonify(st)

    @app.post("/api/update/<action>")
    @api("admin")
    def update_request(action):
        """Ask the root updater (via a flag file watched by a systemd path unit) to check or apply. The updater re-verifies everything itself."""
        if action not in ("check", "apply"):
            return err("unknown action", 404)
        if action == "apply" and not update_status()["signing_key"]:
            return err("no release signing key is pinned on this server, so updates cannot be verified (see SECURITY.md)", 409)
        try:
            fd = os.open(config.UPDATE_REQUEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            return err("a request is already waiting for the updater", 409)
        except OSError as e:
            return err(f"cannot queue the request: {e.strerror}", 500)
        with os.fdopen(fd, "w") as f:
            f.write(action)
        db.add_event(None, "info", "update", f"Update {action} requested by {request.user['username']}")
        return jsonify(ok=True, queued=action), 202

    @app.get("/api/analysis")
    @api()
    def analysis():
        """Bottleneck / misconfiguration findings from live port stats and the latest config backups."""
        ids = [int(x) for x in request.args.get("device_ids", "").split(",") if x.strip().isdigit()]
        return jsonify(analyze.analyze(ids or None))

    @app.post("/api/analysis/fix")
    @api()
    def analysis_fix():
        """Apply fixes for finding ids: {ids:[...], dry_run (default TRUE)}. Commands are derived server-side, never taken from the client."""
        d = body()
        ids = d.get("ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(x, str) and len(x) < 200 for x in ids):
            return err("ids must be a non-empty list of finding ids")
        if len(ids) > 200:
            return err("max 200 fixes per run")
        return jsonify(analyze.fix(ids, d.get("dry_run", True) is not False, request.user["username"]))

    @app.get("/api/devices/<int:dev_id>/features")
    @api()
    def device_features(dev_id):
        dev = core.load_device(dev_id)
        return jsonify(features.describe(dev)) if dev else err("not found", 404)

    @app.post("/api/devices/<int:dev_id>/features/<key>")
    @api()
    def device_feature_apply(dev_id, key):
        """{value, mode: set|remove, dry_run (default TRUE)}. Values are validated and commands built server-side."""
        if key not in features.FORM:
            return err("unknown feature", 404)
        d = body()
        return jsonify(features.run(dev_id, key, d, d.get("dry_run", True) is not False, request.user["username"]))

    @app.get("/api/devices/<int:dev_id>/aruba")
    @api()
    def device_aruba(dev_id):
        dev = core.load_device(dev_id)
        return jsonify(arubacfg.describe(dev)) if dev else err("not found", 404)

    @app.post("/api/devices/<int:dev_id>/aruba/<key>")
    @api()
    def device_aruba_apply(dev_id, key):
        """{params..., dry_run (default TRUE)}. Every value is validated and the commands are built server-side."""
        if key not in arubacfg.OPS:
            return err("unknown operation", 404)
        d = body()
        return jsonify(arubacfg.run(dev_id, key, d.get("params") or {}, d.get("dry_run", True) is not False, request.user["username"]))

    @app.post("/api/lldp/push")
    @api()
    def lldp_push():
        """Turn LLDP on/off on devices: {device_ids:[...], enable (default true), dry_run (default TRUE)}"""
        d = body()
        try:
            ids = [int(x) for x in d.get("device_ids", [])]
        except (TypeError, ValueError):
            return err("device_ids must be numbers")
        if not ids:
            return err("no devices selected")
        if len(ids) > 100:
            return err("max 100 devices per run")
        return jsonify(lldppush.run(ids, d.get("enable", True) is not False, d.get("dry_run", True) is not False, request.user["username"]))

    @app.post("/api/devices/bulk")
    @api()
    def devices_bulk():
        """Apply one setting to many devices: {ids:[...], cred_id?, group_id?, site?, poll_interval?, enabled?}"""
        d = body()
        ids = [int(x) for x in d.get("ids", [])]
        sets = {k: d[k] for k in ("cred_id", "group_id", "site", "poll_interval", "enabled") if k in d}
        if not ids or not sets:
            return err("ids and at least one field required")
        try:
            clean = clean_device({k: v for k, v in sets.items()}, partial=True)
        except ValueError as e:
            return err(str(e))
        db.ex(f"UPDATE devices SET {','.join(k + '=?' for k in clean)} WHERE id IN ({','.join('?' * len(ids))})", (*clean.values(), *ids))
        return jsonify(updated=len(ids))

    @app.get("/api/drivers")
    @api()
    def drivers_list():
        return jsonify(drivers.describe())

    # ---------------- admin ----------------
    def settings_view():
        s = db.get_settings()
        s["matrix_token_set"] = bool(s.pop("matrix_token_enc", ""))        # the token itself is never sent back
        s["discord_webhook_set"] = bool(s.pop("discord_webhook_enc", ""))  # nor the webhook URL (it contains a token)
        for k in ("matrix_last", "discord_last"):
            try:
                s[k] = json.loads(s[k]) if s.get(k) else None
            except ValueError:
                s[k] = None
        return s

    @app.get("/api/settings")
    @api()
    def settings_get():
        return jsonify(settings_view())

    @app.put("/api/settings")
    @api("admin")
    def settings_put():
        d = body()
        for k in ("matrix_token_enc", "matrix_last", "discord_webhook_enc", "discord_last"):
            d.pop(k, None)
        tok = d.pop("matrix_token", None)
        hook = d.pop("discord_webhook", None)
        if hook not in (None, "") and not notify.WEBHOOK_RE.match(str(hook).strip()):
            return err("that does not look like a Discord webhook URL (https://discord.com/api/webhooks/<id>/<token>)")
        if d.get("discord_min_severity", "warning") not in notify.RANK:
            return err("severity must be info, warning or critical")
        if "matrix_homeserver" in d and d["matrix_homeserver"] and not notify.valid_homeserver(str(d["matrix_homeserver"]).strip()):
            return err("Matrix homeserver must be a URL like https://matrix.example.org")
        if "matrix_room" in d and d["matrix_room"] and not notify.ROOM_RE.match(str(d["matrix_room"]).strip()):
            return err("Matrix room must look like !abc123:example.org or #alerts:example.org")
        if d.get("matrix_min_severity", "warning") not in notify.RANK:
            return err("severity must be info, warning or critical")
        for k in ("matrix_homeserver", "matrix_room"):
            if k in d:
                d[k] = str(d[k]).strip()
        try:
            db.set_settings(d)
        except (TypeError, ValueError):
            return err("invalid value")
        if hook not in (None, ""):
            notify.store_webhook(str(hook).strip())
        elif hook == "" and d.get("clear_discord_webhook"):
            notify.store_webhook("")
        if tok is not None and tok != "":
            notify.store_token(str(tok).strip())
        elif tok == "" and d.get("clear_matrix_token"):
            notify.store_token("")
        return jsonify(settings_view())

    @app.post("/api/notify/discord/test")
    @api("admin")
    def discord_test():
        st = db.get_settings()
        try:
            notify.discord_send(notify.webhook(), "info", "NetHub test message: Discord alerts are working.", 0, title="\u2705 TEST")
        except notify.MatrixError as e:
            notify._record_discord(False, str(e))
            return err(str(e), 502)
        except Exception as e:
            notify._record_discord(False, type(e).__name__)
            return err(f"could not send: {type(e).__name__}", 502)
        notify._record_discord(True)
        return jsonify(ok=True)

    @app.post("/api/notify/matrix/test")
    @api("admin")
    def matrix_test():
        """Send a test message with the saved settings (and the saved token) and report exactly what happened."""
        st = db.get_settings()
        try:
            notify.send_text(st, notify.token(), "\u2705 NetHub test message: Matrix alerts are working.", "<b>\u2705 NetHub test message</b>: Matrix alerts are working.")
        except notify.MatrixError as e:
            notify._record(False, str(e))
            return err(str(e), 502)
        except Exception as e:
            notify._record(False, str(e))
            return err(f"could not send: {type(e).__name__}", 502)
        notify._record(True)
        return jsonify(ok=True)

    @app.get("/api/users")
    @api("admin")
    def users_list():
        return jsonify(db.q("SELECT id, username, role, created FROM users ORDER BY username"))

    @app.post("/api/users")
    @api("admin")
    def users_create():
        d = body()
        if len(d.get("password", "")) < 10 or not d.get("username"):
            return err("username and a password of at least 10 characters required")
        try:
            i = db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES(?,?,?,?)",
                      (d["username"], generate_password_hash(d["password"]), "admin" if d.get("role") == "admin" else "viewer", time.time()))
        except Exception:
            return err("username exists")
        db.add_event(None, "info", "auth", f"User {d['username']} created by {request.user['username']}")
        return jsonify(id=i), 201

    @app.delete("/api/users/<int:i>")
    @api("admin")
    def users_del(i):
        if db.one("SELECT COUNT(*) n FROM users WHERE role='admin'")["n"] <= 1 and db.one("SELECT role FROM users WHERE id=?", (i,)) == {"role": "admin"}:
            return err("cannot delete the last admin")
        gone = db.one("SELECT username FROM users WHERE id=?", (i,))
        db.ex("DELETE FROM users WHERE id=?", (i,))
        db.add_event(None, "info", "auth", f"User {(gone or {}).get('username', i)} deleted by {request.user['username']}")
        return jsonify(ok=True)

    @app.get("/api/tokens")
    @api("admin")
    def tokens_list():
        return jsonify(db.q("SELECT id, name, role, created, last_used FROM api_tokens"))

    @app.post("/api/tokens")
    @api("admin")
    def tokens_create():
        d = body()
        t = "nh_" + secrets.token_urlsafe(32)
        db.ex("INSERT INTO api_tokens(name,token_hash,role,created) VALUES(?,?,?,?)",
              (d.get("name", "token"), hashlib.sha256(t.encode()).hexdigest(), "admin" if d.get("role") == "admin" else "viewer", time.time()))
        db.add_event(None, "info", "auth", f"API token '{d.get('name', 'token')}' ({'admin' if d.get('role') == 'admin' else 'viewer'}) created by {request.user['username']}")
        return jsonify(token=t), 201

    @app.delete("/api/tokens/<int:i>")
    @api("admin")
    def tokens_del(i):
        db.ex("DELETE FROM api_tokens WHERE id=?", (i,))
        db.add_event(None, "info", "auth", f"API token #{i} revoked by {request.user['username']}")
        return jsonify(ok=True)

    @app.get("/metrics")
    @api()
    def prometheus():
        lines = ["# TYPE nethub_device_up gauge", "# TYPE nethub_device_in_bps gauge", "# TYPE nethub_device_errors gauge"]
        esc = lambda s: str(s or "").replace("\\", "\\\\").replace('"', '\\"')
        for d in db.q("SELECT name, host, vendor, site, status, latency_ms, in_bps, out_bps, err_delta FROM devices WHERE enabled=1"):
            lab = f'name="{esc(d["name"])}",host="{esc(d["host"])}",vendor="{esc(d["vendor"])}",site="{esc(d["site"])}"'
            lines.append(f'nethub_device_up{{{lab}}} {1 if d["status"] == "up" else 0}')
            lines.append(f'nethub_device_in_bps{{{lab}}} {d["in_bps"] or 0}')
            lines.append(f'nethub_device_out_bps{{{lab}}} {d["out_bps"] or 0}')
            lines.append(f'nethub_device_errors{{{lab}}} {d["err_delta"] or 0}')
            if d["latency_ms"] is not None:
                lines.append(f'nethub_device_latency_ms{{{lab}}} {d["latency_ms"]}')
        return Response("\n".join(lines) + "\n", mimetype="text/plain")

    @app.errorhandler(404)
    def _404(e):
        return (err("not found", 404)) if request.path.startswith("/api/") else (e.get_response() if hasattr(e, "get_response") else ("not found", 404))

    @app.errorhandler(413)
    def _413(e):
        return err("request too large", 413)

    @app.errorhandler(500)
    def _500(e):
        app.logger.exception("unhandled error")
        return err("internal error (details are in the server log)", 500)

    @app.after_request
    def headers(r):
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["Referrer-Policy"] = "same-origin"
        r.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; "
                                                "base-uri 'none'; form-action 'self'; object-src 'none'")
        r.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        r.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        r.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if request.path.startswith("/api/") or request.path == "/" or request.path.startswith("/static/"):
            r.headers["Cache-Control"] = "no-store" if request.path.startswith("/api/") else "no-cache"   # no-cache: revalidate, so an upgrade shows at once
        return r

    return app
