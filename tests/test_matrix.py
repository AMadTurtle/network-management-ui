import os, sys, tempfile, json, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k")
from werkzeug.security import generate_password_hash
from nethub import db, notify
db.init()
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)

# fake homeserver
import requests
sent, mode = [], {"status": 200}
class R:
    def __init__(s, code, js): s.status_code, s._j, s.text = code, js, json.dumps(js)
    def json(s): return s._j
def fake(method, url, json=None, headers=None, timeout=None, verify=None):
    sent.append((method, url, json, headers, verify))
    if mode["status"] != 200: return R(mode["status"], {"errcode": "M_FORBIDDEN"})
    if "/directory/room/" in url: return R(200, {"room_id": "!resolved:example.org"})
    return R(200, {"event_id": "$e1"})
requests.request = fake
H = {"X-NetHub": "1"}
from nethub.wsgi import app
db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES('a',?,'admin',1)", (generate_password_hash("x" * 12),))
db.ex("INSERT INTO users(username,pw_hash,role,created) VALUES('v',?,'viewer',1)", (generate_password_hash("x" * 12),))
c = app.test_client(); c.post("/api/login", json={"username": "a", "password": "x" * 12}, headers=H)
v = app.test_client(); v.post("/api/login", json={"username": "v", "password": "x" * 12}, headers=H)

# off by default: events do not call out
db.add_event(None, "critical", "device_down", "sw1 is unreachable"); time.sleep(0.3)
check("disabled by default", not sent)

TOKEN = "syt_secrettoken123"
for bad_hs in ("matrix.example.org", "ftp://x", "https://a b"):
    check("rejects homeserver " + bad_hs, c.put("/api/settings", json={"matrix_homeserver": bad_hs}, headers=H).status_code == 400)
check("rejects bad room", c.put("/api/settings", json={"matrix_room": "alerts"}, headers=H).status_code == 400)
check("rejects bad severity", c.put("/api/settings", json={"matrix_min_severity": "loud"}, headers=H).status_code == 400)
check("viewer cannot configure", v.put("/api/settings", json={"matrix_enabled": True}, headers=H).status_code == 403)
r = c.put("/api/settings", json={"matrix_enabled": True, "matrix_homeserver": "https://matrix.example.org/", "matrix_room": "#alerts:example.org",
                                "matrix_min_severity": "warning", "matrix_token": TOKEN, "matrix_verify_tls": False}, headers=H).json
check("token never returned", TOKEN not in json.dumps(r) and r["matrix_token_set"] is True and "matrix_token_enc" not in r)
check("token stored encrypted", TOKEN not in json.dumps(db.get_settings()) and notify.token() == TOKEN)
check("token not exposed on GET either", TOKEN not in c.get("/api/settings").text and TOKEN not in v.get("/api/settings").text)

# test button: resolves alias, sends with bearer token, verify flag honoured
r = c.post("/api/notify/matrix/test", headers=H)
m, url, body, hdr, ver = sent[-1]
check("test message sent", r.status_code == 200 and m == "PUT" and "/rooms/%21resolved%3Aexample.org/send/m.room.message/" in url and hdr["Authorization"] == "Bearer " + TOKEN and ver is False)
check("alias resolved first", any("/directory/room/%23alerts%3Aexample.org" in s[1] for s in sent))
check("last status recorded", c.get("/api/settings").json["matrix_last"]["ok"] is True)

# events: threshold, recoveries, html escaping
sent.clear()
db.add_event(None, "info", "config_changed", "boring"); db.add_event(None, "warning", "link_down", "sw1 <Gi1/0/1> link down & more"); db.add_event(None, "info", "device_up", "sw1 is reachable again")
time.sleep(0.6)
bodies = [s[2] for s in sent if s[0] == "PUT"]
check("warning + recovery sent, info skipped", len(bodies) == 2 and "boring" not in json.dumps(bodies), )
b = [x for x in bodies if "link down" in x["body"]][0]
check("html escaped, plain body kept", "&lt;Gi1/0/1&gt;" in b["formatted_body"] and "&amp;" in b["formatted_body"] and "<Gi1/0/1>" in b["body"] and "WARNING" in b["body"])
c.put("/api/settings", json={"matrix_recoveries": False}, headers=H); sent.clear()
db.add_event(None, "info", "device_up", "again"); time.sleep(0.3)
check("recoveries can be turned off", not sent)

# failures are recorded, never raised; rate limit holds alerts back
mode["status"] = 403; sent.clear()
db.add_event(None, "critical", "device_down", "sw2 down"); time.sleep(0.5)
last = c.get("/api/settings").json["matrix_last"]
check("failure recorded", last["ok"] is False and "refused" in last["error"] and TOKEN not in last["error"])
r = c.post("/api/notify/matrix/test", headers=H); check("test button reports the error", r.status_code == 502 and "refused" in r.json["error"])
mode["status"] = 200; sent.clear(); notify._sent["matrix"].clear(); notify._suppressed["matrix"][0] = 0
for i in range(30): db.add_event(None, "critical", "device_down", f"dev{i} down")
time.sleep(1.5)
n = len([s for s in sent if s[0] == "PUT"])
check("rate limited to 20/min", n == notify.MAX_PER_MIN and notify._suppressed["matrix"][0] == 10, )
# remove token
c.put("/api/settings", json={"matrix_token": "", "clear_matrix_token": True, "matrix_enabled": False}, headers=H)
check("token removed", c.get("/api/settings").json["matrix_token_set"] is False)
print("ALL PASS" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
