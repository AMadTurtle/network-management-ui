import os, sys, tempfile, json, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from werkzeug.security import generate_password_hash
from nethub import db, notify
db.init()
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
import requests
posts, mode = [], {"status": 204}
class R:
    def __init__(s, code, js=None): s.status_code, s._j, s.text = code, js or {}, ""
    def json(s): return s._j
def fake_post(url, json=None, timeout=None, verify=None, **kw):
    posts.append((url, json, verify))
    return R(mode["status"], {"retry_after": 0.01} if mode["status"] == 429 else None)
requests.post = fake_post
HOOK = "https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123456789xyz"
H = {"X-NetHub": "1"}
from nethub.wsgi import app
db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES('a',?,'admin',1)", (generate_password_hash("x" * 12),))
db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES('v',?,'viewer',1)", (generate_password_hash("x" * 12),))
c = app.test_client(); c.post("/api/login", json={"username": "a", "password": "x" * 12}, headers=H)
v = app.test_client(); v.post("/api/login", json={"username": "v", "password": "x" * 12}, headers=H)
db.add_event(None, "critical", "device_down", "off by default"); time.sleep(0.3)
check("disabled by default", not posts)
for bad_url in ("https://evil.example/api/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123456789xyz", "http://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123456789xyz", "https://discord.com/api/webhooks/12/short", "https://discord.com.evil.io/api/webhooks/123456789012345678/abcDEF_ghi-JKLmno0123456789xyz"):
    check("rejects " + bad_url[:40], c.put("/api/settings", json={"discord_webhook": bad_url}, headers=H).status_code == 400)
check("viewer cannot configure", v.put("/api/settings", json={"discord_enabled": True}, headers=H).status_code == 403)
r = c.put("/api/settings", json={"discord_enabled": True, "discord_webhook": HOOK, "discord_min_severity": "warning"}, headers=H).json
check("webhook never returned", HOOK not in json.dumps(r) and "abcDEF" not in json.dumps(r) and r["discord_webhook_set"] is True)
check("webhook stored encrypted", "abcDEF" not in json.dumps(db.get_settings()) and notify.webhook() == HOOK and "abcDEF" not in c.get("/api/settings").text + v.get("/api/settings").text)
r = c.post("/api/notify/discord/test", headers=H)
check("test sent to the webhook, TLS verified", r.status_code == 200 and posts[-1][0] == HOOK and posts[-1][2] is None)
posts.clear()
db.add_event(None, "warning", "link_down", "sw1 *Gi1/0/1* @everyone link_down"); db.add_event(None, "info", "config_changed", "boring"); db.add_event(None, "info", "device_up", "sw1 up")
time.sleep(0.7)
p = [x[1] for x in posts]
check("warning + recovery sent, info skipped", len(p) == 2 and "boring" not in json.dumps(p))
e = [x for x in p if "Gi1" in x["embeds"][0]["description"]][0]
check("no mention pings, markdown escaped", e["allowed_mentions"] == {"parse": []} and "\\*Gi1/0/1\\*" in e["embeds"][0]["description"] and "\\@everyone" in e["embeds"][0]["description"])
check("colour by severity", e["embeds"][0]["color"] == 0xF39C12 and "WARNING" in e["embeds"][0]["title"])
posts.clear(); mode["status"] = 429
try: notify.discord_send(HOOK, "info", "x"); check("429 retried once then ok/raise", False)
except notify.MatrixError: check("429 retried once", len(posts) == 2)
mode["status"] = 404; posts.clear()
db.add_event(None, "critical", "device_down", "sw2 down"); time.sleep(0.5)
last = c.get("/api/settings").json["discord_last"]
check("failure recorded without the webhook URL", last["ok"] is False and "rejected" in last["error"] and "abcDEF" not in json.dumps(last))
r = c.post("/api/notify/discord/test", headers=H); check("test button reports error", r.status_code == 502 and "abcDEF" not in r.text)
c.put("/api/settings", json={"discord_webhook": "", "clear_discord_webhook": True, "discord_enabled": False}, headers=H)
check("webhook removed", c.get("/api/settings").json["discord_webhook_set"] is False)
mode["status"] = 204; posts.clear(); db.add_event(None, "critical", "device_down", "after off"); time.sleep(0.3); check("off again", not posts)
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
