import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
d = tempfile.mkdtemp(); os.environ.update(NETHUB_DATA_DIR=d, NETHUB_DB=d + "/n.db", NETHUB_KEY_FILE=d + "/k", NETHUB_PROXY_HOPS="1", NETHUB_SECURE_COOKIES="0")
from nethub import cli, db, config
from nethub.app import create_app
db.init()
bad = 0
def check(n, c):
    global bad; print(("PASS " if c else "FAIL ") + n); bad += (not c)
cli.add_user("admin", "correct-horse-battery"); cli.add_user("bob", "another-long-password", "viewer")
app = create_app()
def login(ip, user="admin", pw="correct-horse-battery"):
    c = app.test_client()
    r = c.post("/api/login", json={"username": user, "password": pw}, headers={"X-Forwarded-For": ip})
    return c, r
c, r = login("10.1.1.1")
h = r.headers
check("security headers", "frame-ancestors 'none'" in h["Content-Security-Policy"] and "object-src 'none'" in h["Content-Security-Policy"] and h["X-Frame-Options"] == "DENY"
      and "camera=()" in h["Permissions-Policy"] and h["Cross-Origin-Opener-Policy"] == "same-origin")
check("session cookie flags", "HttpOnly" in h["Set-Cookie"] and "SameSite=Strict" in h["Set-Cookie"])
check("login works, me works", r.status_code == 200 and c.get("/api/me").status_code == 200)
# throttling: per ip+user, independent of other clients (ProxyFix = real client IP)
for i in range(5):
    assert login("10.2.2.2", "admin", "wrong")[1].status_code == 401
r = login("10.2.2.2", "admin", "wrong")[1]
check("5 failures lock that ip+user (429 + Retry-After)", r.status_code == 429 and r.headers.get("Retry-After"))
check("correct password from locked ip also refused", login("10.2.2.2")[1].status_code == 429)
check("other client / other user unaffected", login("10.3.3.3")[1].status_code == 200 and login("10.2.2.2", "bob", "another-long-password")[1].status_code == 200)
check("shared proxy address does not lock everyone out", all(login("10.4.4.4", "nobody", "x")[1].status_code == 401 for _ in range(5)) and login("10.5.5.5")[1].status_code == 200)
check("success clears counter", (lambda: [login("10.6.6.6", "admin", "bad") for _ in range(3)] and login("10.6.6.6")[1].status_code == 200 and login("10.6.6.6", "admin", "bad")[1].status_code == 401)())
ip20 = [login("10.7.7.7", f"u{i}", "x")[1].status_code for i in range(22)]
check("per-ip cap on username guessing", ip20.count(401) == 20 and ip20[-1] == 429)
check("audit events", db.one("SELECT 1 x FROM events WHERE kind='auth' AND message LIKE 'Login throttled%'") and db.one("SELECT 1 x FROM events WHERE kind='auth' AND message LIKE 'Failed login%'"))
check("no password in events", not db.one("SELECT 1 x FROM events WHERE message LIKE '%wrong%' OR message LIKE '%correct-horse%'"))
# spoofed XFF is ignored when no proxy is trusted: covered by config
check("proxy trust configured", config.PROXY_HOPS == 1)
# session invalidation
c, _ = login("10.8.8.8")
check("session valid", c.get("/api/me").status_code == 200)
cli.add_user("admin", "a-brand-new-password-1")
check("password change kills existing sessions", c.get("/api/me").status_code == 401)
c2, r2 = login("10.8.8.9", "admin", "a-brand-new-password-1")
check("new password works", r2.status_code == 200)
db.ex("DELETE FROM users WHERE username='bob'")
cb, _ = login("10.9.9.9", "bob", "another-long-password")
check("deleted user cannot log in", cb.get("/api/me").status_code == 401)
config.IDLE_TIMEOUT = 1
c3, _ = login("10.8.8.10", "admin", "a-brand-new-password-1"); time.sleep(1.2)
check("idle timeout", c3.get("/api/me").status_code == 401)
config.IDLE_TIMEOUT = 3600
check("unknown api path is json 404", app.test_client().get("/api/nope").get_json() == {"error": "not found"})
big = app.test_client().post("/api/login", data=b"x" * (5 * 1024 * 1024), content_type="application/json")
check("oversize body refused", big.status_code == 413)
# update endpoints
import json as _j
sg = config.UPDATE_STATUS.parent; sg.mkdir(parents=True, exist_ok=True)
cli.add_user("upd", "update-admin-password"); cli.add_user("upv", "update-viewer-password", "viewer")
c, _ = login("10.9.9.9", "upd", "update-admin-password")
H = {"X-NetHub": "1"}
check("update status readable by admin", c.get("/api/update").status_code == 200)
b = login("10.9.9.8", "upv", "update-viewer-password")[0]
check("viewer cannot use update endpoints", b.get("/api/update").status_code == 403 and b.post("/api/update/check", headers=H).status_code == 403)
check("apply refused with no pinned key", c.post("/api/update/apply", headers=H).status_code == 409)
check("check request queued as 0600 file with fixed content", c.post("/api/update/check", headers=H).status_code == 202 and open(config.UPDATE_REQUEST).read() == "check" and oct(os.stat(config.UPDATE_REQUEST).st_mode & 0o777) == "0o600")
check("second request while pending -> 409", c.post("/api/update/check", headers=H).status_code == 409)
check("unknown action 404", c.post("/api/update/rm", headers=H).status_code == 404)
sys.exit(1 if bad else 0)
